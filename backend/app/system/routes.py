import logging
from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.calendar import service as calendar
from app.core.config import get_settings
from app.db.models import AuditLog, SystemState, User
from app.db.session import get_db

log = logging.getLogger("system")
router = APIRouter(tags=["system"])

PHASE = {"current": 6, "name": "OANDA Practice Broker",
         "next": "Phase 7 - Controlled live deployment"}


def get_state(db: Session) -> SystemState:
    from app.trading.state import system_state
    return system_state(db)  # safe defaults: analysis only, no new trades


@router.get("/api/health")
def health(db: Session = Depends(get_db)):
    """Public, minimal. Used by Render's health check and to wake the server. When the database can't be
    reached the server itself is still fine, so it answers 200 with status "unavailable": the site then shows a
    clear "back soon" screen instead of loading forever, and a new version can still go live."""
    try:
        db.execute(text("select 1"))
    except Exception as e:
        db.rollback()
        log.warning("health: database unavailable: %s", str(e).splitlines()[0][:200])
        return {"status": "unavailable", "reason": "database"}
    return {"status": "ok"}


def _account_banner(db: Session, st) -> dict:
    """What every screen's banner shows: which account and which kind of money is in use right now."""
    from app.db.models import BrokerAccount
    from app.trading.analytics import TITLES, source_of
    src = source_of(st.broker)
    if st.mode != "paper":
        src = "analysis"
    acct = db.get(BrokerAccount, st.broker_account_id) if st.broker_account_id else None
    from app.brokers.service import TITLES as BROKERS, kind_of
    name = None
    if acct is not None:
        num = acct.account_id or ""
        name = f"{BROKERS.get(kind_of(st.broker), acct.kind)} {acct.label or ''} ···{num[-4:]}".replace("  ", " ").strip()
    text = {"analysis": "Analysis only: no trades are placed", "paper": "Paper: pretend money",
            "signals": "Signals only: you place trades yourself", "demo": f"Demo account: pretend money at {name or 'your broker'}",
            "real": f"REAL MONEY: {name or 'your broker'}"}[src]
    return {"source": src, "title": TITLES.get(src, "Analysis"), "name": name, "text": text, "real": src == "real"}


@router.get("/api/system/status")
def status(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    s = get_settings()
    st = get_state(db)
    return {
        "environment": s.environment,
        "phase": PHASE,
        "mode": st.mode,
        "new_trades_enabled": st.new_trades_enabled,
        "broker": st.broker,
        "emergency_stop": st.emergency_stop,
        "live_trading_available": s.live_trading_enabled,  # server switch LIVE_TRADING_ENABLED
        "live_unlocked": s.live_trading_enabled and st.live_unlocked_at is not None,
        "real_unproven": st.real_unproven_at is not None,
        "account": _account_banner(db, st),
        "data_provider": {"name": "oanda", "configured": s.oanda_configured, "environment": s.oanda_environment},
        "ai": {"provider": "gemini", "configured": bool(s.gemini_api_key), "model": s.gemini_model},
        "economic_calendar": {"name": calendar.provider_name(), "configured": calendar.configured()},
        "database": "ok",
    }


@router.get("/api/system/audit")
def audit_log(limit: int = 50, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The owner sees the whole platform's log; everyone else sees only their own actions."""
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(min(max(limit, 1), 200))
    if user.role != "owner":
        q = q.where(AuditLog.actor == user.email)
    rows = db.scalars(q).all()
    return {"items": [{"id": r.id, "actor": r.actor, "action": r.action, "detail": r.detail,
                       "time": r.created_at.isoformat()} for r in rows]}
