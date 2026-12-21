"""Stop-loss suggestions. The AI may only SUGGEST a new stop; the user approves; plain code decides.

Rules (no AI, checked when suggested AND again at approval on a fresh price):
- the trade must still be open,
- the stop may only move to LESS risk: up for a buy, down for a sell,
- the new stop must stay on the safe side of the current price, at least MIN_GAP_PIPS away (else it would close
  the trade at once or be refused by the broker),
- a suggestion expires after SUGGESTION_MINUTES (prices move).
Targets are not changed by suggestions: not every connected broker can change a target safely in one step.
"""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.db.models import Position, StopSuggestion
from app.market_data.instruments import CATALOGUE, pip_size

SUGGESTION_MINUTES = 30
MIN_GAP_PIPS = 2.0


class StopError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def check_stop_move(direction: int, current_stop: float, new_stop: float, price: float | None, pip: float) -> list[dict]:
    """Every rule as a pass/fail line, in plain words."""
    checks = []
    less_risk = (new_stop - current_stop) * direction > 0
    checks.append({"name": "Less risk", "passed": less_risk,
                   "detail": ("The new stop is closer to profit than the old one." if less_risk else
                              "A stop may only move to less risk (up for a buy, down for a sell).")})
    if price is None:
        checks.append({"name": "Fresh price", "passed": False, "detail": "No fresh price, so the stop can't be checked."})
        return checks
    gap = (price - new_stop) * direction / pip
    safe = gap >= MIN_GAP_PIPS
    checks.append({"name": "Safe side of price", "passed": safe,
                   "detail": (f"{gap:.1f} pips from the current price {price}." if safe else
                              f"Only {gap:.1f} pips from the current price {price} (need {MIN_GAP_PIPS:g}+ on the safe side).")})
    return checks


def _price(quotes: dict, pos: Position) -> float | None:
    q = quotes.get(pos.instrument)
    if not q or q.get("stale"):
        return None
    return float(q["bid"] if pos.direction == 1 else q["ask"])  # the price the trade would close at


def _dp(instrument: str) -> int:
    ins = CATALOGUE.get(instrument)
    return ins.digits if ins else 5


def suggest(db: Session, position_id: int, new_stop: float, reason: str, quotes: dict, now: datetime,
            source: str = "assistant") -> StopSuggestion:
    pos = db.get(Position, position_id)
    if pos is None or pos.status != "open":
        raise StopError(404, "That trade isn't open.")
    new_stop = round(float(new_stop), _dp(pos.instrument))
    checks = check_stop_move(pos.direction, float(pos.stop), new_stop, _price(quotes, pos), pip_size(pos.instrument))
    failed = [c["detail"] for c in checks if not c["passed"]]
    if failed:
        raise StopError(409, "That stop change isn't allowed: " + " ".join(failed))
    for old in db.scalars(select(StopSuggestion).where(StopSuggestion.position_id == pos.id, StopSuggestion.status == "pending")).all():
        old.status, old.note, old.decided_at = "expired", "Replaced by a newer suggestion.", now
    sug = StopSuggestion(position_id=pos.id, old_stop=float(pos.stop), new_stop=new_stop, reason=(reason or "")[:500],
                         source=source, status="pending", created_at=now, expires_at=now + timedelta(minutes=SUGGESTION_MINUTES))
    db.add(sug)
    db.commit()
    return sug


def expire_old(db: Session, now: datetime) -> None:
    for s in db.scalars(select(StopSuggestion).where(StopSuggestion.status == "pending", StopSuggestion.expires_at < now)).all():
        s.status, s.note = "expired", "Not approved in time."
    db.commit()


def _broker_for(db: Session, pos: Position):
    from app.execution.broker import PaperBroker, SignalBroker
    from app.core.config import get_settings
    from app.trading import state as st
    from app.trading.cycle import make_broker
    if pos.broker == "paper":
        return PaperBroker(db, get_settings().paper_slippage_pips)
    if pos.broker == "signals":
        return SignalBroker(db)
    if st.system_state(db).broker != pos.broker:
        raise StopError(409, "This trade is on another account. Switch to that account first, then approve.")
    return make_broker(db)


def approve(db: Session, sug: StopSuggestion, quotes: dict, now: datetime, actor: str) -> Position:
    from app.execution.oanda_broker import BrokerError
    from app.trading.cycle import _exec_lock
    from app.execution.lock import ExecutionBusy
    if sug.status != "pending":
        raise StopError(409, f"This suggestion is already {sug.status}.")
    if now > sug.expires_at:
        sug.status, sug.note, sug.decided_at = "expired", "Not approved in time.", now
        db.commit()
        raise StopError(409, "This suggestion expired, because prices move. Ask again for a fresh one.")
    pos = db.get(Position, sug.position_id)
    if pos is None or pos.status != "open":
        sug.status, sug.note, sug.decided_at = "expired", "The trade is no longer open.", now
        db.commit()
        raise StopError(409, "That trade is no longer open.")
    checks = check_stop_move(pos.direction, float(pos.stop), float(sug.new_stop), _price(quotes, pos), pip_size(pos.instrument))
    failed = [c["detail"] for c in checks if not c["passed"]]
    if failed:
        sug.status, sug.note, sug.decided_at = "failed", "Checked again at approval: " + " ".join(failed), now
        db.commit()
        raise StopError(409, "Checked again on a fresh price, and the change is no longer allowed: " + " ".join(failed))
    broker = _broker_for(db, pos)
    try:
        with _exec_lock(db):
            db.refresh(sug)
            if sug.status != "pending":
                raise StopError(409, f"This suggestion is already {sug.status}.")
            broker.move_stop(pos, float(sug.new_stop))
    except ExecutionBusy as e:
        raise StopError(409, str(e))
    except (BrokerError, NotImplementedError) as e:
        sug.status, sug.note, sug.decided_at = "failed", f"The broker did not move the stop: {e}"[:500], now
        db.commit()
        raise StopError(502, f"The broker did not move the stop, so nothing changed: {e}")
    finally:
        if hasattr(broker, "close_session"):
            broker.close_session()
    sug.status, sug.note, sug.decided_at = "approved", "You approved it. Stop moved.", now
    pos.manage_note = (((pos.manage_note or "") + " ") if pos.manage_note else "") + f"Stop moved to {float(sug.new_stop)} (suggestion approved)."
    db.commit()
    audit(db, actor, "trading.stop_moved", position_id=pos.id, old=float(sug.old_stop), new=float(sug.new_stop), source=sug.source)
    return pos


def reject(db: Session, sug: StopSuggestion, now: datetime, actor: str) -> None:
    if sug.status != "pending":
        raise StopError(409, f"This suggestion is already {sug.status}.")
    sug.status, sug.note, sug.decided_at = "rejected", "You rejected it.", now
    db.commit()
    audit(db, actor, "trading.stop_suggestion_rejected", suggestion_id=sug.id)


def as_dict(s: StopSuggestion, pos: Position | None) -> dict:
    return {"id": s.id, "position_id": s.position_id, "status": s.status, "old_stop": float(s.old_stop),
            "new_stop": float(s.new_stop), "reason": s.reason, "source": s.source, "note": s.note,
            "created_at": s.created_at.isoformat(), "expires_at": s.expires_at.isoformat(),
            "pair": pos.instrument.replace("_", "/") if pos else None,
            "side": None if pos is None else ("Buy" if pos.direction == 1 else "Sell")}
