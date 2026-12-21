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
            "live_available": get_settings().live_trading_enabled, "kinds": svc.kinds_available(),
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


class MetaApiIn(BaseModel):
    environment: Literal["practice", "live"] = "practice"
    platform: Literal["mt4", "mt5"] = "mt5"
    login: str = Field(min_length=3, max_length=20)
    password: str = Field(min_length=1, max_length=100)
    server: str = Field(min_length=2, max_length=80)
    label: str = Field(default="", max_length=80)


@router.post("/metaapi", status_code=201)
def connect_metaapi(body: MetaApiIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Adds a MetaTrader 4/5 account through MetaApi. The MT password goes to MetaApi only; it isn't stored here."""
    try:
        row, info = svc.connect_metaapi(db, body.environment, body.login, body.password, body.server, body.platform,
                                        body.label)
    except svc.BrokerSetupError as e:
        db.rollback()
        audit(db, user.email, "broker.connect_failed", kind="metaapi", environment=body.environment)
        raise HTTPException(e.status, str(e))
    audit(db, user.email, "broker.connected", kind="metaapi", environment=row.environment, account=body.login)
    return svc.as_dict(row, None) | {"foreign_trades": info.get("foreign_trades") or 0, "connecting": info.get("connecting")}


class CapitalIn(BaseModel):
    environment: Literal["practice", "live"] = "practice"
    identifier: str = Field(min_length=3, max_length=254)
    api_key: str = Field(min_length=8, max_length=64)
    password: str = Field(min_length=1, max_length=100)
    account_id: str = Field(default="", max_length=30)
    label: str = Field(default="", max_length=80)


@router.post("/capital", status_code=201)
def connect_capital(body: CapitalIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Adds a Capital.com account with the user's own API key."""
    try:
        row, info = svc.connect_capital(db, body.environment, body.identifier, body.api_key, body.password,
                                        body.account_id, body.label)
    except svc.BrokerSetupError as e:
        db.rollback()
        audit(db, user.email, "broker.connect_failed", kind="capital", environment=body.environment)
        raise HTTPException(e.status, str(e))
    audit(db, user.email, "broker.connected", kind="capital", environment=row.environment, account=row.account_id)
    return svc.as_dict(row, None) | {"foreign_trades": info.get("foreign_trades") or 0}


class ExnessIn(BaseModel):
    environment: Literal["practice", "live"] = "practice"
    account_id: str = Field(min_length=3, max_length=20)
    api_key: str = Field(min_length=5, max_length=200)
    private_key: str = Field(min_length=64, max_length=4000)
    gateway: str = Field(default="https://api.exness.com", max_length=200)
    label: str = Field(default="", max_length=80)


@router.post("/exness", status_code=201)
def connect_exness(body: ExnessIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Adds an Exness trading account through the official Exness Trader API with the user's own key."""
    try:
        row, info = svc.connect_exness(db, body.environment, body.account_id, body.api_key, body.private_key,
                                       body.gateway, body.label)
    except svc.BrokerSetupError as e:
        db.rollback()
        audit(db, user.email, "broker.connect_failed", kind="exness", environment=body.environment)
        raise HTTPException(e.status, str(e))
    audit(db, user.email, "broker.connected", kind="exness", environment=row.environment, account=row.account_id)
    return svc.as_dict(row, None) | {"foreign_trades": info.get("foreign_trades") or 0}


@router.get("/ctrader/start")
def ctrader_start(user: User = Depends(get_current_user)):
    """The cTrader sign-in page to send the user to."""
    try:
        return {"url": svc.ctrader_start(user.id)}
    except svc.BrokerSetupError as e:
        raise HTTPException(e.status, str(e))


class CTraderFinishIn(BaseModel):
    code: str = Field(min_length=4, max_length=400)
    state: str = Field(min_length=10, max_length=2000)


@router.post("/ctrader/finish")
def ctrader_finish(body: CTraderFinishIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        rows, skipped = svc.ctrader_finish(db, user.id, body.code, body.state)
    except svc.BrokerSetupError as e:
        db.rollback()
        audit(db, user.email, "broker.connect_failed", kind="ctrader")
        raise HTTPException(e.status, str(e))
    # Check each new account once, so the list shows whether it works.
    now = datetime.now(timezone.utc)
    for row in rows:
        try:
            info = svc.check_account(svc.broker_for_account(db, row))
            row.checked_at, row.check_error, row.currency = now, None, info["currency"]
        except (BrokerError, svc.BrokerSetupError) as e:
            row.checked_at, row.check_error = now, str(e)
        db.commit()
        audit(db, user.email, "broker.connected", kind="ctrader", environment=row.environment, account=row.account_id)
    active = st.system_state(db).broker_account_id
    return {"accounts": [svc.as_dict(r, active) for r in rows], "skipped": skipped}


@router.post("/{account}/check")
def check(account: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, account)
    now = datetime.now(timezone.utc)
    try:
        b = svc.broker_for_account(db, row)
        if row.kind == "metaapi":
            info = svc.finish_metaapi_check(row, b)
        else:
            info = svc.check_account(b)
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
    if row.kind == "metaapi":  # stop it at MetaApi too, so it isn't billed for nothing
        try:
            svc.remove_metaapi(row)
        except BrokerError as e:
            db.rollback()
            raise HTTPException(502, f"{e} Nothing was removed.")
    db.delete(row)
    db.commit()
    audit(db, user.email, "broker.removed", kind=row.kind, environment=row.environment, account=row.account_id)
