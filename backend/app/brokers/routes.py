"""Connect, check and remove your own broker accounts."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.brokers import service as svc
from app.core.audit import audit
from app.core.config import get_settings
from app.db.models import BrokerAccount, Position, User
from app.db.session import get_db
from app.execution.oanda_broker import BrokerError
from app.trading import state as st

router = APIRouter(prefix="/api/brokers", tags=["brokers"])


class ConnectIn(BaseModel):
    kind: Literal["oanda"] = "oanda"
    environment: Literal["practice", "live"] = "practice"
    account_id: str = Field(min_length=5, max_length=60)
    token: str = Field(min_length=10, max_length=300)
    label: str = Field(default="", max_length=80)


def _get(db: Session, account: int) -> BrokerAccount:
    row = db.scalar(select(BrokerAccount).where(BrokerAccount.id == account))
    if row is None:
        raise HTTPException(404, "No such broker account.")
    return row


@router.get("")
def accounts(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    s = st.system_state(db)
    rows = db.scalars(select(BrokerAccount).order_by(BrokerAccount.id)).all()
    return {"accounts": [svc.as_dict(r, s.broker_account_id if s.broker != "paper" else None) for r in rows],
            "broker": s.broker, "server_account": user.role == "owner",
            "live_available": get_settings().live_trading_enabled,
            "live_unlocked": get_settings().live_trading_enabled and s.live_unlocked_at is not None,
            "live_problem": svc.live_problem(db) if get_settings().live_trading_enabled and s.live_unlocked_at else None}


@router.post("", status_code=201)
def connect(body: ConnectIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        row, info = svc.connect_oanda(db, body.environment, body.account_id, body.token, body.label)
    except svc.BrokerSetupError as e:
        db.rollback()
        audit(db, user.email, "broker.connect_failed", kind=body.kind, environment=body.environment)
        raise HTTPException(e.status, str(e))
    audit(db, user.email, "broker.connected", kind=row.kind, environment=row.environment, account=row.account_id)
    out = svc.as_dict(row, None)
    out["foreign_trades"] = info["foreign_trades"]
    return out


@router.post("/{account}/check")
def check(account: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, account)
    now = datetime.now(timezone.utc)
    try:
        b = svc.broker_for_account(db, row)
        info = svc.check_oanda(b)
        row.checked_at, row.check_error, row.currency = now, None, info["currency"]
    except (BrokerError, svc.BrokerSetupError) as e:
        row.checked_at, row.check_error = now, str(e)
        info = None
    db.commit()
    return svc.as_dict(row, st.system_state(db).broker_account_id) | {"ok": info is not None,
                                                                     "foreign_trades": info["foreign_trades"] if info else None}


@router.delete("/{account}", status_code=204)
def remove(account: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, account)
    s = st.system_state(db)
    if s.broker_account_id == row.id:
        if s.broker != "paper" and db.scalar(select(Position.id).where(Position.status == "open").limit(1)):
            raise HTTPException(409, "This account has open trades here. Close them, then switch to paper first.")
        s.broker_account_id = None
        if s.broker != "paper":
            s.broker, s.new_trades_enabled = "paper", False
    db.delete(row)
    db.commit()
    audit(db, user.email, "broker.removed", kind=row.kind, environment=row.environment, account=row.account_id)
