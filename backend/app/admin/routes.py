"""Owner-only page: see who uses the platform, approve or block accounts, open or close sign-ups."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import require_owner
from app.core import email as mail
from app.core.audit import audit
from app.core.platform import platform_settings
from app.core.tenant import as_user
from app.db.models import Position, SystemState, User
from app.db.session import get_db
from app.trading import state as st

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


@router.get("/users")
def users(db: Session = Depends(get_db), _: User = Depends(require_owner)):
    rows = db.scalars(select(User).order_by(User.id)).all()
    modes = dict(db.execute(select(SystemState.user_id, SystemState.mode).execution_options(all_users=True)).all())
    brokers = dict(db.execute(select(SystemState.user_id, SystemState.broker).execution_options(all_users=True)).all())
    open_pos = dict(db.execute(select(Position.user_id, func.count(Position.id)).where(Position.status == "open")
                               .group_by(Position.user_id).execution_options(all_users=True)).all())
    return {"users": [{"id": u.id, "name": u.name, "email": u.email, "role": u.role, "active": u.is_active,
                       "email_verified": u.email_verified_at is not None, "created_at": _iso(u.created_at),
                       "last_login_at": _iso(u.last_login_at), "mode": modes.get(u.id, "analysis_only"),
                       "broker": brokers.get(u.id, "paper"), "open_positions": open_pos.get(u.id, 0)} for u in rows]}


def _target(db: Session, user_id: int, owner: User) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "No such user.")
    if u.id == owner.id or u.role == "owner":
        raise HTTPException(409, "You can't change the owner account here.")
    return u


@router.post("/users/{user_id}/approve")
def approve(user_id: int, db: Session = Depends(get_db), owner: User = Depends(require_owner)):
    u = _target(db, user_id, owner)
    if u.email_verified_at is None:
        u.email_verified_at = datetime.now(timezone.utc)
        db.commit()
        audit(db, owner.email, "admin.user_approved", user=u.email)
    return {"id": u.id, "email_verified": True}


class ActiveIn(BaseModel):
    active: bool


@router.post("/users/{user_id}/active")
def set_active(user_id: int, body: ActiveIn, db: Session = Depends(get_db), owner: User = Depends(require_owner)):
    u = _target(db, user_id, owner)
    u.is_active = body.active
    if not body.active:
        u.session_version = (u.session_version or 0) + 1  # signs them out everywhere
        with as_user(db, u.id):  # no new trades; open trades keep their stops and targets
            s = st.system_state(db)
            s.new_trades_enabled = False
            db.commit()
    db.commit()
    audit(db, owner.email, "admin.user_active", user=u.email, active=body.active)
    return {"id": u.id, "active": u.is_active}


class PlatformIn(BaseModel):
    signups_open: bool
    ai_user_daily_limit: int = Field(ge=0, le=1000)
    max_users: int = Field(ge=1, le=100000)


def _platform_out(db: Session) -> dict:
    p = platform_settings(db)
    return {"signups_open": p.signups_open, "ai_user_daily_limit": p.ai_user_daily_limit, "max_users": p.max_users,
            "email_ready": mail.ready(), "users": db.scalar(select(func.count(User.id)))}


@router.get("/platform")
def get_platform(db: Session = Depends(get_db), _: User = Depends(require_owner)):
    return _platform_out(db)


@router.put("/platform")
def put_platform(body: PlatformIn, db: Session = Depends(get_db), owner: User = Depends(require_owner)):
    p = platform_settings(db)
    p.signups_open, p.ai_user_daily_limit, p.max_users = body.signups_open, body.ai_user_daily_limit, body.max_users
    p.updated_by = owner.email
    db.commit()
    audit(db, owner.email, "admin.platform", **body.model_dump())
    return _platform_out(db)


# ---------------- automatic trading switch ----------------

class AutoRunIn(BaseModel):
    on: bool


def _auto_run_out(db: Session) -> dict:
    from app.core.config import get_settings
    p = platform_settings(db)
    s = get_settings()
    return {"on": bool(p.auto_run_on), "minutes": s.auto_run_minutes, "runs_here": s.run_worker,
            "changed_at": _iso(p.auto_run_changed_at), "changed_by": p.auto_run_changed_by,
            "last_at": _iso(p.auto_run_last_at), "last_result": p.auto_run_last_result}


@router.get("/auto-run")
def get_auto_run(db: Session = Depends(get_db), _: User = Depends(require_owner)):
    return _auto_run_out(db)


@router.put("/auto-run")
def put_auto_run(body: AutoRunIn, db: Session = Depends(get_db), owner: User = Depends(require_owner)):
    from app.core.config import get_settings
    if body.on and not get_settings().run_worker:
        raise HTTPException(409, "This server can't run trading by itself. Use the outside timer instead.")
    p = platform_settings(db)
    if bool(p.auto_run_on) != body.on:
        p.auto_run_on = body.on
        p.auto_run_changed_at = datetime.now(timezone.utc)
        p.auto_run_changed_by = owner.email
        if body.on:
            p.auto_run_last_at = None  # first round within half a minute of Start
        db.commit()
        audit(db, owner.email, "admin.auto_run", on=body.on)
    return _auto_run_out(db)
