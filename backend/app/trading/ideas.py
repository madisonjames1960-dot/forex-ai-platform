""""Ask me first": the user says "I want to trade today", the bot looks for trades, and each one it finds waits for
the user's Approve or Reject. Nothing reaches any broker until the user taps Approve, and at that moment every check
runs again on fresh prices: emergency stop, loss limits, spread, news, size, broker health and real-money rules.

- The AI never places a trade: it can only start the search. Approve and Reject are buttons the user presses.
- An idea expires after IDEA_MINUTES, or when price has moved too far from where it was found.
- If nothing qualifies, nothing is proposed: no trade is a normal answer.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.db.models import Decision, StrategyDeployment, TradeIdea
from app.market_data.instruments import CATALOGUE, lots
from app.trading import plan as plan_mod
from app.trading import state as st

IDEA_MINUTES = 10        # an idea is a price at a moment: after this, ask again for a fresh one
MAX_DRIFT = 0.25         # no approval once price has moved a quarter of the stop distance past where it was found


class IdeaError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# "Ask me first" window started by "I want to trade": no end time any more (it only lets trading run while the
# mode is analysis-only). Whether a trade needs the owner's tap is decided by auto_approve alone.
ALWAYS = datetime(9999, 12, 31, tzinfo=timezone.utc)


def trading_on(s, now: datetime) -> bool:
    """New trades may be looked for: paper mode with new trades on, or an open "I want to trade" window."""
    window = s.ask_until is not None and now < s.ask_until
    return (s.mode == "paper" and s.new_trades_enabled) or window


def automatic(s) -> bool:
    """The person's own "place trades without my tap" switch, which counts only once the owner has approved automatic
    trading (AUTO_TRADING_ALLOWED). Until then every trade waits for its owner's Approve."""
    from app.core.config import get_settings
    return bool(s.auto_approve) and bool(get_settings().auto_trading_allowed)


def asking(db: Session, now: datetime) -> bool:
    """True = every trade found becomes an idea that waits for the owner's Approve (never an order by itself).
    This is the default, around the clock, paper included. Only the owner's own switch (auto_approve) ends it for
    paper trading; a "find me a trade" window always asks."""
    s = st.system_state(db)
    window = s.ask_until is not None and now < s.ask_until
    return window or (trading_on(s, now) and not automatic(s))


def approval_required(db: Session) -> bool:
    return not automatic(st.system_state(db))


def always(s) -> bool:
    return not automatic(s)


def start_window(db: Session, now: datetime, actor: str) -> datetime:
    """"I want to trade": look for trades (each waits for the owner's tap unless they switched automatic trading on)."""
    s = st.system_state(db)
    s.ask_until = ALWAYS
    db.commit()
    audit(db, actor, "trading.ask_first", on=True, until="until switched off")
    return ALWAYS


def set_automatic(db: Session, on: bool, actor: str, now: datetime) -> None:
    """The owner's own switch. On: trades the bot finds go out without a tap (risk checks still apply).
    Off: every trade waits for Approve again. Pending ideas are kept either way."""
    s = st.system_state(db)
    s.auto_approve, s.auto_approve_at = on, (now if on else None)
    if on:
        s.ask_until = None  # a "find me a trade" window would keep asking; automatic applies to paper trading
    db.commit()
    audit(db, actor, "trading.automatic", on=on)


def stop_window(db: Session, actor: str) -> None:
    s = st.system_state(db)
    s.ask_until = None
    for i in db.scalars(select(TradeIdea).where(TradeIdea.status == "pending")).all():
        i.status, i.note = "expired", "Ask me first was switched off."
    db.commit()
    audit(db, actor, "trading.ask_first", on=False)


def existing(db: Session, deployment_id: int, bar_time: datetime) -> TradeIdea | None:
    return db.scalar(select(TradeIdea).where(TradeIdea.deployment_id == deployment_id, TradeIdea.bar_time == bar_time))


def create(db: Session, dep: StrategyDeployment, sig, result, proposal: dict, bar_time: datetime, now: datetime) -> TradeIdea | None:
    """One idea per strategy, pair and hour. Returns None if this hour already has one."""
    if existing(db, dep.id, bar_time) is not None:
        return None
    s = st.system_state(db)
    idea = TradeIdea(deployment_id=dep.id, strategy=dep.strategy, version=dep.version, instrument=dep.instrument,
                     direction=sig.direction, units=int(result.units), entry_ref=result.entry, stop=sig.stop,
                     target=sig.target, risk_usd=round(float(result.risk_usd), 2), max_hours=sig.max_bars,
                     reason=sig.reason or "", bar_time=bar_time, broker=s.broker, broker_account_id=s.broker_account_id,
                     proposal=_jsonable(proposal | {"risk_pct": float(st.risk_settings(db).risk_per_trade_pct)}),
                     status="pending", created_at=now,
                     expires_at=now + timedelta(minutes=IDEA_MINUTES))
    db.add(idea)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return idea


def _jsonable(d: dict) -> dict:
    import json
    return json.loads(json.dumps(d, default=str))


def expire_old(db: Session, now: datetime) -> None:
    for i in db.scalars(select(TradeIdea).where(TradeIdea.status == "pending", TradeIdea.expires_at < now)).all():
        i.status, i.note = "expired", "Not approved in time."
    db.commit()


def _digits(instrument: str) -> int:
    ins = CATALOGUE.get(instrument)
    return ins.digits if ins else 5


def as_dict(i: TradeIdea, quotes: dict | None = None) -> dict:
    entry, stop = float(i.entry_ref), float(i.stop)
    dp = _digits(i.instrument)
    q = (quotes or {}).get(i.instrument) or {}
    now_px = q.get("ask") if i.direction == 1 else q.get("bid")
    from app.trading.odds import odds_text
    return {"id": i.id, "status": i.status, "pair": i.instrument.replace("_", "/"), "instrument": i.instrument,
            "side": "Buy" if i.direction == 1 else "Sell", "direction": i.direction, "strategy": i.strategy,
            "entry": round(entry, dp), "stop": round(stop, dp), "target": None if i.target is None else round(float(i.target), dp),
            "units": i.units, "lots": lots(i.instrument, i.units), "risk_usd": float(i.risk_usd), "reason": i.reason,
            "risk_pct": (i.proposal or {}).get("risk_pct"), "limit_entry": bool((i.proposal or {}).get("limit")),
            "odds": odds_text((i.proposal or {}).get("tested")), "plan": (i.proposal or {}).get("plan"), "broker": i.broker,
            "real_money": i.broker.endswith("_live"), "signals": i.broker == "signals",
            "price_now": None if now_px is None else round(float(now_px), dp),
            "created_at": i.created_at.isoformat(), "expires_at": i.expires_at.isoformat(),
            "decided_at": i.decided_at.isoformat() if i.decided_at else None, "note": i.note, "position_id": i.position_id}


def find_now(db: Session, now: datetime, actor: str) -> dict:
    """The user asked to trade today: switch on "Ask me first" for the rest of the trading day and look right away."""
    from app.brokers.service import TITLES, kind_of
    from app.execution.oanda_broker import BrokerError
    from app.trading.cycle import _quotes, broker_check, make_broker, process_deployments
    s = st.system_state(db)
    deps = db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True))).all()
    blockers = []
    if not deps:
        blockers.append(lab_status(db))
    if s.emergency_stop:
        blockers.append("Your emergency stop is on, so no trade can open. To release it, tap Release stop in the "
                        "sidebar and then tap OK in the box that asks \"Release the emergency stop?\".")
    if blockers:
        return {"ok": False, "why": "No signal right now.\n\n" + "\n\n".join(blockers), "ideas": [], "checked": [],
                "verdict": "NO TRADE", "no_trade_text": plan_mod.NO_TRADE_TEXT + "\n" + "\n".join(blockers)}
    until = start_window(db, now, actor)
    expire_old(db, now)
    quotes, _ = _quotes(db)
    try:
        broker = make_broker(db)
    except BrokerError as e:
        return {"ok": False, "why": f"Your trading account can't be reached: {e}", "ideas": [], "checked": [],
                "asking_until": until.isoformat()}
    report: list = []
    try:
        summary, ok, bnote, _ = broker_check(db, broker, now)
        process_deployments(db, broker, quotes, now, summary, ok, bnote, on_demand=True, report=report)
    finally:
        if hasattr(broker, "close_session"):
            broker.close_session()
    ids = [r["idea_id"] for r in report if r.get("idea_id")]
    ideas = [as_dict(i, quotes) for i in db.scalars(select(TradeIdea).where(TradeIdea.id.in_(ids), TradeIdea.status == "pending")).all()] if ids else []
    where = "Signals only (you place it yourself)" if s.broker == "signals" else (
        "paper (pretend money)" if s.broker == "paper" else
        f"{TITLES.get(kind_of(s.broker), s.broker)} {'REAL MONEY' if s.broker.endswith('_live') else 'demo'}")
    return {"ok": True, "ideas": ideas, "checked": report, "asking_until": until.isoformat(), "account": where,
            "no_trade": not ideas,
            "verdict": "TRADE" if ideas else "NO TRADE",
            "no_trade_text": None if ideas else plan_mod.no_trade_summary(report),
            "note": ("Each trade waits for your Approve or Reject. Until the trading day ends, the bot keeps looking and "
                     "sends an alert when it finds one. Nothing is placed without your tap.")}


def lab_status(db: Session) -> str:
    """Why no strategy can give signals yet, in plain words, from the Strategy Lab's latest results."""
    choice = (" You can also switch on any strategy yourself (Trading page → Strategies → \"Switch on by my choice\"): "
              "it is not proven, so it trades on paper, demo and signals only.")
    from app.db.models import BacktestRun
    latest: dict = {}
    for r in db.scalars(select(BacktestRun).order_by(BacktestRun.id.desc())).all():
        latest.setdefault((r.strategy, r.instrument), r)
    if not latest:
        return ("No strategy has been tested in the Strategy Lab yet, and none is switched on. Run a test in the Lab, "
                "or switch one on yourself." + choice)
    passed = [k for k, r in latest.items() if r.verdict == "promising"]
    if passed:
        names = ", ".join(f"{st_} on {ins.replace('_', '/')}" for st_, ins in passed[:3])
        return (f"{len(passed)} of your tested strategies passed the Lab ({names}), but none is switched on. "
                "Switch one on under Strategies on the Trading page, then ask again." + choice)
    counts: dict = {}
    for r in latest.values():
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    words = {"rejected": "rejected", "weak": "weak", "insufficient_trades": "not enough trades"}
    summary = ", ".join(f"{n} {words.get(v, v)}" for v, n in sorted(counts.items(), key=lambda x: -x[1]))
    return (f"None of your strategies has passed the Lab yet ({len(latest)} tested: {summary}). Signals only come "
            "from strategies that passed, because the others lost money or had too few trades on prices they never "
            "saw. So there is nothing proven to signal yet." + choice)


def approve(db: Session, idea: TradeIdea, now: datetime, actor: str, confirm_real: bool = False):
    """The user tapped Approve. Every check runs again on fresh prices before anything is sent."""
    from app.execution.oanda_broker import BrokerError, BrokerRejected, BrokerUncertain, RealBroker
    from app.execution.broker import SignalBroker
    from app.trading.cycle import _exec_lock, _quotes, broker_check, make_broker, risk_check
    from app.execution.lock import ExecutionBusy
    if idea.status != "pending":
        raise IdeaError(409, f"This trade idea is already {idea.status}.")
    if now > idea.expires_at:
        _end(db, idea, "expired", "Not approved in time.", now)
        raise IdeaError(409, "This trade idea expired, because prices move. Ask again for a fresh one.")
    s = st.system_state(db)
    if s.emergency_stop:
        raise IdeaError(409, "The emergency stop is on, so nothing can be placed. Release it first.")
    if s.broker != idea.broker or s.broker_account_id != idea.broker_account_id:
        _end(db, idea, "expired", "The trading account changed.", now)
        raise IdeaError(409, "You switched trading accounts since this idea was found. Ask again for a fresh one.")
    dep = db.get(StrategyDeployment, idea.deployment_id)
    if dep is None or not dep.enabled or dep.version != idea.version:
        _end(db, idea, "expired", "The strategy was switched off or changed.", now)
        raise IdeaError(409, "That strategy was switched off or changed since this idea was found.")
    try:
        broker = make_broker(db)
    except BrokerError as e:
        raise IdeaError(502, f"Your trading account can't be reached: {e}")
    try:
        if getattr(broker, "live", False) and dep.owner_choice:
            _end(db, idea, "expired", "A strategy switched on by choice can't use real money.", now)
            raise IdeaError(409, "This strategy was switched on by your choice without a passing Lab test, so it can't "
                                 "trade real money. Use a paper or demo account for it.")
        if getattr(broker, "live", False) and not confirm_real:
            raise IdeaError(428, "This trade uses REAL MONEY. Confirm it to place it.")
        quotes, err = _quotes(db)
        q = quotes.get(idea.instrument)
        if not q or q.get("stale"):
            raise IdeaError(503, f"No fresh price for {idea.instrument.replace('_', '/')} right now, so nothing was placed. {err or ''}".strip())
        if (idea.proposal or {}).get("limit"):  # SLP: approving creates the limit order (its own checks run)
            return _approve_limit(db, idea, dep, broker, quotes, now, actor)
        px = q["ask"] if idea.direction == 1 else q["bid"]
        entry, stop = float(idea.entry_ref), float(idea.stop)
        if (px - entry) * idea.direction > abs(entry - stop) * MAX_DRIFT:
            _end(db, idea, "expired", "Price moved too far from where it was found.", now)
            raise IdeaError(409, "Price has moved too far since this idea was found, so the trade is no longer a good deal. Nothing was placed.")
        summary, ok, bnote, _ = broker_check(db, broker, now)
        p = idea.proposal or {}
        from app.trading.cycle import _tested
        result, _, _, q = risk_check(db, broker, idea.instrument, idea.strategy, idea.direction, stop,
                                     None if idea.target is None else float(idea.target),
                                     float(p.get("last_close") or entry), p.get("atr"), quotes, now, summary, ok, bnote,
                                     asking=True, tested=_tested(db, dep))
        if not result.approved:
            failed = "; ".join(c["detail"] for c in result.checks if not c["passed"])
            _end(db, idea, "failed", f"A safety check said no at approval: {failed}"[:500], now)
            raise IdeaError(409, f"A safety check said no when you approved, so nothing was placed: {failed}")
        if isinstance(broker, RealBroker):
            coid = f"fxai-i{idea.id}"  # stable: a second tap can never become a second real order
        elif isinstance(broker, SignalBroker):
            coid = f"signal:idea:{idea.id}"
        else:
            coid = f"paper:idea:{idea.id}"
        meta = {"strategy": idea.strategy, "version": idea.version, "reason": idea.reason, "max_hours": idea.max_hours}
        try:
            with _exec_lock(db):
                db.refresh(idea)
                if idea.status != "pending":  # a double tap, or another device approved it a moment ago
                    raise IdeaError(409, f"This trade idea is already {idea.status}.")
                pos = broker.open(client_order_id=coid, instrument=idea.instrument, direction=idea.direction,
                                  units=result.units, stop=stop, target=None if idea.target is None else float(idea.target),
                                  quote=q, now=now, meta=meta)
        except ExecutionBusy as e:
            raise IdeaError(409, str(e))
        except BrokerUncertain as e:
            _end(db, idea, "failed", f"Order not confirmed yet: {e}"[:500], now)
            raise IdeaError(502, f"The order was sent but not confirmed yet: {e}. The next check will find it if it went through.")
        except (BrokerRejected, BrokerError) as e:
            _end(db, idea, "failed", f"The broker said no: {e}"[:500], now)
            raise IdeaError(502, f"The broker did not take the order: {e}")
    finally:
        if hasattr(broker, "close_session"):
            broker.close_session()
    from app.trading.cycle import save_memory
    save_memory(db, pos, {**(idea.proposal or {}), "entry_ref": result.entry}, q, now, "approved")
    idea.status, idea.decided_at, idea.position_id = "approved", now, pos.id
    idea.note = "You approved it." + (" Signal sent: place it at your broker." if idea.broker == "signals" else "")
    db.add(Decision(strategy=idea.strategy, instrument=idea.instrument, bar_time=idea.bar_time, direction=idea.direction,
                    outcome="approved", reason=result.summary() + " Approved by you." + (
                        " Signal sent: you place this trade yourself." if idea.broker == "signals" else ""),
                    proposal=idea.proposal, checks=result.checks, position_id=pos.id))
    db.commit()
    audit(db, actor, "trading.idea_approved", idea_id=idea.id, position_id=pos.id, broker=idea.broker,
          instrument=idea.instrument, units=int(result.units))
    return pos


def _approve_limit(db: Session, idea: TradeIdea, dep: StrategyDeployment, broker, quotes: dict, now: datetime, actor: str):
    from app.strategies import registry
    from app.strategies.base import Signal
    from app.trading import limits
    from app.trading.cycle import _tested, broker_check, risk_check
    strat = registry.get(db, idea.strategy)
    lim = (idea.proposal or {})["limit"]
    sig = Signal(idea.direction, float(idea.stop), None if idea.target is None else float(idea.target), idea.reason,
                 entry=float(lim["entry"]), invalid_close=lim.get("invalid_close"))
    summary, ok, bnote, _ = broker_check(db, broker, now)
    result, _, _, _ = risk_check(db, broker, idea.instrument, idea.strategy, idea.direction, sig.stop, sig.target,
                                 sig.entry, (idea.proposal or {}).get("atr"), quotes, now, summary, ok, bnote,
                                 asking=True, tested=_tested(db, dep), limit_entry=sig.entry)
    if not result.approved:
        failed = "; ".join(c["detail"] for c in result.checks if not c["passed"])
        _end(db, idea, "failed", f"A safety check said no at approval: {failed}"[:500], now)
        raise IdeaError(409, f"A safety check said no when you approved, so nothing was placed: {failed}")
    po = limits.create(db, broker, dep, strat, sig, result, idea.proposal or {}, idea.bar_time, now, result.checks)
    if po is None:
        _end(db, idea, "failed", "A limit order for this setup already exists.", now)
        raise IdeaError(409, "A limit order for this setup already exists.")
    if po.status == "cancelled":
        _end(db, idea, "failed", po.end_reason or "The broker did not take the limit order.", now)
        raise IdeaError(502, po.end_reason or "The broker did not take the limit order.")
    idea.status, idea.decided_at = "approved", now
    idea.note = ("You approved it. Limit order " + ("placed at the broker." if po.status == "placed"
                                                    else "waits for its trading window.") + " " + limits.describe(po))
    db.commit()
    audit(db, actor, "trading.idea_approved_limit", idea_id=idea.id, order_id=po.id, broker=idea.broker)
    return po


def reject(db: Session, idea: TradeIdea, now: datetime, actor: str) -> None:
    if idea.status != "pending":
        raise IdeaError(409, f"This trade idea is already {idea.status}.")
    _end(db, idea, "rejected", "You rejected it.", now)
    audit(db, actor, "trading.idea_rejected", idea_id=idea.id, instrument=idea.instrument)


def _end(db: Session, idea: TradeIdea, status: str, note: str, now: datetime) -> None:
    idea.status, idea.note, idea.decided_at = status, note, now
    db.commit()
