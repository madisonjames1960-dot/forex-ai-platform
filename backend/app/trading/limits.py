"""Limit orders for zone strategies (SLP), live.

Life of one order (owner's SLP rulebook):
  waiting -> (its trading window opens: every risk check again on a fresh price) -> placed at the broker, with the
  stop and target attached -> filled (a Position, managed like every other trade) or cancelled.
Cancel rules, checked every cycle on finished candles: the window ends unfilled; price reaches the target first; a
candle closes beyond the zone; the 4-hour bias stops agreeing; the zone is touched before the window opens; trading
is switched off, new trades are paused, the emergency stop is on, or the strategy is switched off.
The broker also holds an expiry (good-till-date) where it supports one, so an order can't outlive its window even
if the platform is down.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.db.models import Decision, PendingOrder, Position, StrategyDeployment
from app.execution.broker import SignalBroker
from app.execution.oanda_broker import BrokerError, BrokerRejected, BrokerUncertain, RealBroker
from app.market_data.instruments import TIMEFRAMES
from app.strategies.base import Signal
from app.trading import state as st

OPEN = ("waiting", "placed")


def _pair(i: str) -> str:
    return i.replace("_", "/")


def client_id(db: Session, broker, dep: StrategyDeployment, bar_time: datetime) -> str:
    if isinstance(broker, RealBroker):  # short (MetaTrader allows 26), letters/digits/dash, stable per candle
        return f"fxai-l{dep.id}-{int(bar_time.timestamp())}"
    from app.core.tenant import current_user_id
    kind = "signal" if isinstance(broker, SignalBroker) else "paper"
    return f"{kind}:{current_user_id(db) or 0}:L{dep.id}:{int(bar_time.timestamp())}"


def describe(po: PendingOrder) -> str:
    side = "BUY LIMIT" if po.direction == 1 else "SELL LIMIT"
    t = f", target {float(po.target):g}" if po.target is not None else ""
    return (f"{side} {_pair(po.instrument)} at {float(po.entry):g}, stop {float(po.stop):g}{t}. "
            f"Valid {po.active_from:%H:%M}-{po.expires_at:%H:%M} UTC.")


def _notify(db: Session, po: PendingOrder, key: str, title: str, body: str) -> None:
    try:
        from app.notify.service import send
        send(db, "trade_opened", f"limit:{po.id}:{key}", title, body)
    except Exception:  # an alert must never break trading
        db.rollback()


def create(db: Session, broker, dep: StrategyDeployment, strat, sig: Signal, result, proposal: dict,
           bar_time: datetime, now: datetime, checks: list | None = None) -> PendingOrder | None:
    """A new limit order from a signal the risk engine approved (sized from the limit price)."""
    coid = client_id(db, broker, dep, bar_time)
    if db.scalar(select(PendingOrder).where(PendingOrder.client_order_id == coid)):
        return None  # this candle's order already exists
    step = TIMEFRAMES.get(strat.timeframe, timedelta(minutes=15))
    start, end = strat.order_window(bar_time + step)
    po = PendingOrder(deployment_id=dep.id, client_order_id=coid, broker=broker.name, strategy=dep.strategy,
                      version=dep.version, instrument=dep.instrument, direction=sig.direction, units=result.units,
                      entry=sig.entry, stop=sig.stop, target=sig.target, invalid_close=sig.invalid_close,
                      risk_usd=round(float(result.risk_usd), 2), bar_time=bar_time, active_from=start, expires_at=end,
                      status="waiting", reason=sig.reason or "", proposal=_jsonable(proposal), created_at=now,
                      checked_until=bar_time + step)
    db.add(po)
    db.commit()
    d = Decision(strategy=dep.strategy, instrument=dep.instrument, bar_time=bar_time, direction=sig.direction,
                 outcome="limit_order", reason=f"{result.summary()} Limit order: {describe(po)}",
                 proposal=_jsonable(proposal), checks=checks or result.checks)
    db.add(d)
    db.commit()
    po.proposal = {**(po.proposal or {}), "decision_id": d.id}
    db.commit()
    audit(db, "system", "limit.created", order_id=po.id, instrument=po.instrument, entry=float(po.entry), broker=po.broker)
    if now >= start:
        activate(db, broker, po, now)
    elif isinstance(broker, SignalBroker):
        _notify(db, po, "new", f"Signal coming: {_pair(po.instrument)}", "Limit order waits for its window. " + describe(po))
    return po


def _jsonable(d: dict) -> dict:
    import json
    return json.loads(json.dumps(d or {}, default=str))


def activate(db: Session, broker, po: PendingOrder, now: datetime) -> str:
    """Send it to the broker. Returns the new status."""
    from app.execution.lock import ExecutionBusy
    from app.trading.cycle import _exec_lock
    try:
        with _exec_lock(db):
            db.refresh(po)
            if po.status != "waiting":
                return po.status
            broker.place_limit(po)
    except ExecutionBusy:
        return po.status  # try again next cycle
    except BrokerRejected as e:
        return end(db, broker, po, f"The broker did not take the limit order: {e}", now, at_broker=False)
    except BrokerUncertain as e:  # maybe it arrived: the next check finds it at the broker, or it ends
        po.status, po.placed_at = "placed", now
        po.end_reason = f"Not confirmed yet: {e}"[:500]
        db.commit()
        return po.status
    except BrokerError as e:
        return end(db, broker, po, f"Broker error placing the limit order: {e}", now, at_broker=False)
    po.status, po.placed_at = "placed", now
    db.commit()
    audit(db, "system", "limit.placed", order_id=po.id, broker_order_id=po.broker_order_id, broker=po.broker)
    if isinstance(broker, SignalBroker):
        _notify(db, po, "placed", f"Signal: {_pair(po.instrument)} limit order",
                "Place this at your broker now: " + describe(po) + " Cancel it if it hasn't filled by the end time.")
    return po.status


def end(db: Session, broker, po: PendingOrder, why: str, now: datetime, at_broker: bool = True) -> str:
    """Cancel. If the broker filled it a moment before, it becomes a trade instead."""
    if po.status not in OPEN:
        return po.status
    if at_broker and po.status == "placed" and broker is not None:
        try:
            broker.cancel_limit(po)
        except BrokerError as e:
            po.end_reason = f"Cancel failed, trying again next check: {e}"[:500]
            db.commit()
            return po.status
        try:
            if broker.limit_state(po, now, *_market(db, po)) == "filled":
                return _filled(db, broker, po, now)
        except BrokerError:
            pass
    po.status, po.end_reason, po.ended_at = "cancelled", why[:500], now
    db.commit()
    _decision(db, po, "limit_cancelled", f"Limit order cancelled: {why}")
    audit(db, "system", "limit.cancelled", order_id=po.id, why=why[:200])
    if isinstance(broker, SignalBroker) and po.placed_at:
        _notify(db, po, "cancel", f"Cancel your {_pair(po.instrument)} limit order", why)
    return "cancelled"


def _decision(db: Session, po: PendingOrder, outcome: str, reason: str, position_id: int | None = None) -> None:
    did = (po.proposal or {}).get("decision_id")
    d = db.get(Decision, did) if did else None
    if d is not None:
        d.outcome, d.reason, d.position_id = outcome, (d.reason + " " + reason)[:4000], position_id
        db.commit()


def _filled(db: Session, broker, po: PendingOrder, now: datetime) -> str:
    po.status, po.ended_at = "filled", now
    po.end_reason = None
    db.commit()
    pos = db.get(Position, po.position_id) if po.position_id else None
    if pos is not None:
        from app.trading.cycle import save_memory
        save_memory(db, pos, po.proposal or {}, None, now, "limit")
        where = "simulated" if pos.simulated else f"at {getattr(broker, 'title', 'your broker')}"
        _decision(db, po, "approved", f"Limit order filled {where} at {float(pos.entry_price):g}.", pos.id)
    audit(db, "system", "limit.filled", order_id=po.id, position_id=po.position_id)
    return "filled"


def _market(db: Session, po: PendingOrder):
    """5-minute candles and the live quote, for simulated fills."""
    from app.market_data import service as market
    bars = []
    try:
        for b in market.get_candles(db, po.instrument, "M5", 60)["candles"]:
            bars.append({"time": datetime.fromtimestamp(b["time"], timezone.utc), "open": b["open"], "high": b["high"],
                         "low": b["low"]})
    except Exception:
        bars = []
    from app.trading.cycle import _quotes
    q = _quotes(db)[0].get(po.instrument)
    return bars, (q if q and not q.get("stale") else None)


def sync_fills(db: Session, broker, now: datetime) -> list[str]:
    """Record fills BEFORE reconciliation, so a filled limit order is never mistaken for a trade opened elsewhere."""
    notes = []
    for po in db.scalars(select(PendingOrder).where(PendingOrder.status == "placed", PendingOrder.broker == broker.name)).all():
        try:
            if broker.limit_state(po, now, *_market(db, po)) == "filled":
                _filled(db, broker, po, now)
                notes.append(f"Limit order filled: {_pair(po.instrument)}.")
        except BrokerError as e:
            notes.append(f"{_pair(po.instrument)} limit order: could not check ({e}).")
    return notes


def manage(db: Session, broker, quotes: dict, now: datetime, summary=None, broker_ok: bool = True,
           broker_note: str = "") -> list[str]:
    """Every cycle: fills, cancel rules, and sending orders whose window just opened."""
    from app.strategies import registry
    from app.trading import ideas as ideas_mod
    notes: list[str] = []
    orders = db.scalars(select(PendingOrder).where(PendingOrder.status.in_(OPEN), PendingOrder.broker == broker.name)).all()
    if not orders:
        return notes
    sysrow = st.system_state(db)
    asking = ideas_mod.asking(db, now)
    frames: dict = {}
    for po in orders:
        dep = db.get(StrategyDeployment, po.deployment_id)
        stop_why = ("The emergency stop is on." if sysrow.emergency_stop
                    else "The strategy was switched off." if dep is None or not dep.enabled
                    else "Trading was switched off." if sysrow.mode != "paper" and not asking
                    else "New trades are paused." if not sysrow.new_trades_enabled and not asking
                    else "Strategy switched on by your choice can't use real money."
                    if getattr(broker, "live", False) and dep.owner_choice else None)
        if stop_why:
            end(db, broker, po, stop_why, now)
            continue
        try:
            if po.status == "placed":
                state = broker.limit_state(po, now, *_market(db, po))
                if state == "filled":
                    _filled(db, broker, po, now)
                    notes.append(f"Limit order filled: {_pair(po.instrument)}.")
                    continue
                if state == "gone":
                    end(db, broker, po, "It is no longer at the broker (cancelled or expired there).", now, at_broker=False)
                    continue
        except BrokerError as e:
            notes.append(f"{_pair(po.instrument)} limit order: could not check ({e}).")
            continue
        if now >= po.expires_at:
            end(db, broker, po, "The trading window ended before price came back to the entry.", now)
            continue
        strat = registry.get(db, po.strategy)
        if strat is None or strat.version != po.version:
            end(db, broker, po, "The strategy changed.", now)
            continue
        why = _rule_check(db, po, strat, dep, frames, quotes)
        if why:
            end(db, broker, po, why, now)
            continue
        if po.status == "waiting" and now >= po.active_from:
            why = _recheck(db, broker, po, quotes, now, summary, broker_ok, broker_note)
            if why:
                end(db, broker, po, why, now, at_broker=False)
                continue
            activate(db, broker, po, now)
    return notes


def _rule_check(db: Session, po: PendingOrder, strat, dep, frames: dict, quotes: dict) -> str | None:
    """The rulebook's cancel rules on the candles that finished since the last check."""
    from app.analysis.indicators import bars_to_frame
    from app.market_data import service as market
    key = po.instrument
    if key not in frames:
        try:
            res = market.get_candles(db, po.instrument, strat.timeframe, min(strat.warmup + 100, 5000))
            df = bars_to_frame(res["candles"])
            frames[key] = df[df["complete"]] if res.get("live", True) else None
        except Exception:
            frames[key] = None
    df = frames[key]
    if df is None or df.empty:
        return None  # no fresh candles: keep the order, check again next cycle
    step = TIMEFRAMES.get(strat.timeframe, timedelta(minutes=15))
    since = po.checked_until or po.bar_time + step
    d, entry = int(po.direction), float(po.entry)
    q = quotes.get(po.instrument) or {}
    half = (q["ask"] - q["bid"]) / 2 if q.get("ask") and q.get("bid") else 0.0
    new = df[df.index + step > since]
    for t, b in new.iterrows():
        close_t = t + step
        if po.status == "waiting" and close_t <= po.active_from and \
                ((d == 1 and b["low"] + half < entry) or (d == -1 and b["high"] - half > entry)):
            return "Price came back to the zone before the trading window opened, so the zone is used up."
        if po.target is not None and ((d == 1 and b["high"] - half >= float(po.target)) or
                                      (d == -1 and b["low"] + half <= float(po.target))):
            return "Price reached the target before the order filled."
        if po.invalid_close is not None and ((d == 1 and b["close"] < float(po.invalid_close)) or
                                             (d == -1 and b["close"] > float(po.invalid_close))):
            return "A candle closed beyond the zone, so the setup failed."
    if len(new):
        po.checked_until = (new.index[-1] + step).to_pydatetime()
        db.commit()
        if len(df) > strat.warmup:
            a = strat.prepare(df, dep.params)
            sig = Signal(d, float(po.stop), None if po.target is None else float(po.target), po.reason, entry=entry)
            if not strat.keep_pending(len(df) - 1, a, dep.params, sig):
                return "The 4-hour trend no longer agrees with this order."
    return None


def _recheck(db: Session, broker, po: PendingOrder, quotes: dict, now: datetime, summary=None, ok: bool = True,
             bnote: str = "") -> str | None:
    """Every risk check again on a fresh price when the window opens (size may shrink, never grow risk)."""
    from app.trading.cycle import _tested, risk_check
    dep = db.get(StrategyDeployment, po.deployment_id)
    from app.trading import ideas as ideas_mod
    result, _, _, _ = risk_check(db, broker, po.instrument, po.strategy, int(po.direction), float(po.stop),
                                 None if po.target is None else float(po.target), float(po.entry),
                                 (po.proposal or {}).get("atr"), quotes, now, summary, ok, bnote,
                                 asking=ideas_mod.asking(db, now), tested=_tested(db, dep), limit_entry=float(po.entry),
                                 exclude_order=po.id)
    if not result.approved:
        failed = "; ".join(c["detail"] for c in result.checks if not c["passed"])
        return f"A safety check said no when the window opened: {failed}"
    po.units, po.risk_usd = result.units, round(float(result.risk_usd), 2)
    db.commit()
    return None


def cancel_all(db: Session, broker, why: str, now: datetime) -> int:
    """Emergency stop / switching account: end every open limit order of this broker."""
    n = 0
    for po in db.scalars(select(PendingOrder).where(PendingOrder.status.in_(OPEN), PendingOrder.broker == broker.name)).all():
        if end(db, broker, po, why, now) == "cancelled":
            n += 1
    return n


def as_dict(po: PendingOrder) -> dict:
    return {"id": po.id, "strategy": po.strategy, "instrument": po.instrument, "direction": po.direction,
            "units": float(po.units), "entry": float(po.entry), "stop": float(po.stop),
            "target": None if po.target is None else float(po.target), "risk_usd": float(po.risk_usd),
            "status": po.status, "broker": po.broker, "broker_order_id": po.broker_order_id,
            "active_from": po.active_from.isoformat(), "expires_at": po.expires_at.isoformat(),
            "reason": po.reason, "end_reason": po.end_reason, "position_id": po.position_id,
            "created_at": po.created_at.isoformat(), "description": describe(po)}


def cancel_everywhere(db: Session, why: str, now: datetime) -> list[str]:
    """Emergency stop: cancel every open limit order on every account it was sent to. Failures are reported and
    retried every cycle (the cycle cancels anything still open while the emergency stop is on)."""
    from app.core.config import get_settings
    from app.execution.broker import PaperBroker
    failed = []
    real = None
    for po in db.scalars(select(PendingOrder).where(PendingOrder.status.in_(OPEN))).all():
        try:
            if po.broker == "paper":
                b = PaperBroker(db, get_settings().paper_slippage_pips)
            elif po.broker == "signals":
                b = SignalBroker(db)
            else:
                if real is None:
                    from app.brokers.service import current_broker
                    real = current_broker(db)
                b = real if real.name == po.broker else None
            if b is None or end(db, b, po, why, now) != "cancelled":
                failed.append(f"{_pair(po.instrument)} limit order")
        except Exception as e:  # noqa: BLE001 - keep going; report it
            db.rollback()
            failed.append(f"{_pair(po.instrument)} limit order ({e})")
    if real is not None and hasattr(real, "close_session"):
        real.close_session()
    return failed
