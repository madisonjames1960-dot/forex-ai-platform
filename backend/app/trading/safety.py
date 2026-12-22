"""Emergency stop and loss-limit liquidation policy.

Policy (the same for paper, practice and real-money accounts):
1. Emergency stop ON  -> no new orders anywhere (risk engine + execution guard), AND every open trade is
   closed at the market price. A trade that fails to close (broker error, no price, wrong account selected)
   is retried on every cycle (about every 5 minutes) while the emergency stop stays on, with an alert.
2. A loss limit is already past (daily, weekly or drawdown, counting open trades' losses) -> every open
   trade is closed the same way and new trades are switched off. This only happens if prices jumped past
   the stops, because new trades are only allowed when every stop together still fits inside the limits.
3. Releasing the emergency stop never reopens anything and never switches new trades back on.
Nothing here is reachable by the AI except "switch the emergency stop on", which only makes things safer.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.db.models import Position
from app.trading import state as st

log = logging.getLogger("safety")


def _alert(db: Session, key: str, title: str, body: str) -> None:
    try:
        from app.notify.service import send
        send(db, "risk_alerts", key, title, body)
    except Exception:
        db.rollback()


def close_position(db: Session, p: Position, reason: str, quotes: dict, now: datetime) -> Position:
    """Close one open trade at the market. Raises on failure (caller decides whether to go on)."""
    from app.brokers.service import TITLES, is_real, kind_of
    from app.execution.broker import PaperBroker, SignalBroker
    from app.execution.oanda_broker import BrokerError
    from app.core.config import get_settings
    if is_real(p.broker):
        from app.brokers.service import current_broker
        b = current_broker(db)
        if b.name != p.broker:
            raise BrokerError("this trade is on a broker account that isn't selected now. Pick it on the Trading page.")
        try:
            b.close(p, None, reason, now)
        except BrokerError as e:
            raise BrokerError(f"{TITLES.get(kind_of(p.broker), 'The broker')} could not close {p.instrument}: {e}")
        finally:
            if hasattr(b, "close_session"):
                b.close_session()
        return p
    q = quotes.get(p.instrument)
    if not q:
        raise LookupError(f"No live price for {p.instrument}; cannot close safely right now.")
    if p.broker == "signals":
        broker = SignalBroker(db)
    else:
        broker = PaperBroker(db, get_settings().paper_slippage_pips)
    slip = broker.slippage_pips * (0.01 if p.instrument.endswith("JPY") else 0.0001)
    price = (q["bid"] - slip) if p.direction == 1 else (q["ask"] + slip)
    broker.close(p, price, reason, now)
    return p


def liquidate_all(db: Session, reason: str, actor: str, quotes: dict | None = None,
                  now: datetime | None = None) -> dict:
    """Close every open trade. Goes on past failures and reports them (never stops at the first one)."""
    now = now or datetime.now(timezone.utc)
    if quotes is None:
        from app.trading.cycle import _quotes
        quotes = _quotes(db)[0]
    closed, failed = [], []
    from app.trading import limits  # waiting limit orders first, so nothing new can fill while trades are closed
    for what in limits.cancel_everywhere(db, reason, now):
        failed.append({"id": None, "instrument": what, "error": "could not be cancelled yet"})
    for p in db.scalars(select(Position).where(Position.status == "open").order_by(Position.id)).all():
        try:
            close_position(db, p, reason, quotes, now)
        except Exception as e:  # noqa: BLE001 - every failure is reported and retried, none is fatal
            db.rollback()
            failed.append({"id": p.id, "instrument": p.instrument, "error": str(e)[:300]})
            audit(db, actor, "safety.close_failed", position_id=p.id, reason=reason, error=str(e)[:300])
            continue
        closed.append(p.id)
        audit(db, actor, "trading.position_closed", position_id=p.id, reason=reason, broker=p.broker,
              price=None if p.exit_price is None else float(p.exit_price))
    if failed:
        _alert(db, f"close-failed:{now:%Y%m%d%H}", "Some trades could not be closed",
               f"{len(failed)} trade(s) are still open: " + "; ".join(f"{f['instrument']}: {f['error']}" for f in failed)[:400]
               + " I will keep trying every few minutes while the emergency stop is on.")
    return {"closed": closed, "failed": failed}


def activate_emergency_stop(db: Session, actor: str, reason: str = "", close_now: bool = True) -> dict:
    """Emergency stop ON: no new orders, then close every open trade (see policy above)."""
    s = st.system_state(db)
    was_on = s.emergency_stop
    s.emergency_stop, s.new_trades_enabled = True, False
    db.commit()
    if not was_on:
        audit(db, actor, "system.emergency_stop", on=True, reason=reason[:200])
        _alert(db, f"estop:True:{datetime.now(timezone.utc):%Y%m%d%H%M%S}", "Emergency stop ON",
               "No new trades will open. Open trades are being closed at the market price.")
    out = liquidate_all(db, "emergency stop", actor) if close_now else {"closed": [], "failed": []}
    return {"emergency_stop": True, **out}


def sweep(db: Session, quotes: dict, now: datetime, summary=None) -> list[str]:
    """Run every cycle before any new trade: apply the policy above."""
    notes = []
    s = st.system_state(db)
    has_open = db.scalar(select(Position.id).where(Position.status == "open").limit(1)) is not None
    if not has_open:
        return notes
    if s.emergency_stop:
        res = liquidate_all(db, "emergency stop", "system", quotes, now)
        if res["closed"]:
            notes.append(f"Emergency stop: closed {len(res['closed'])} trade(s).")
        if res["failed"]:
            notes.append(f"Emergency stop: {len(res['failed'])} trade(s) still open, retrying next cycle.")
        return notes
    from app.risk.guard import limit_breach
    why = limit_breach(db, quotes, now, summary)
    if why:
        s.new_trades_enabled = False
        db.commit()
        audit(db, "system", "safety.loss_limit_close", reason=why)
        res = liquidate_all(db, "loss limit", "system", quotes, now)
        _alert(db, f"limit-close:{now:%Y%m%d%H}", "Loss limit passed: trades closed",
               f"{why}. I closed {len(res['closed'])} open trade(s) and switched new trades off.")
        notes.append(f"{why}: closed {len(res['closed'])} trade(s), {len(res['failed'])} failed; new trades off.")
    return notes
