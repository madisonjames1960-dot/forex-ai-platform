from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.core.audit import audit
from app.core.config import get_settings
from app.db.models import NotificationLog, PushSubscription, User
from app.db.session import get_db
from app.notify import service

router = APIRouter(prefix="/api/push", tags=["push"])


class SubIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: dict


class EndpointIn(BaseModel):
    endpoint: str


class SettingsIn(BaseModel):
    trade_opened: bool
    trade_closed: bool
    risk_alerts: bool
    ai_vetoes: bool


def _settings(db) -> dict:
    r = service.settings_row(db)
    return {k: getattr(r, k) for k in service.KINDS}


@router.get("/config")
def config(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    recent = db.scalars(select(NotificationLog).order_by(NotificationLog.id.desc()).limit(10)).all()
    return {"configured": service.configured(), "public_key": get_settings().vapid_public_key or None,
            "devices": db.scalar(select(func.count(PushSubscription.id))), "settings": _settings(db),
            "recent": [{"title": n.title, "body": n.body, "kind": n.kind, "delivered": n.delivered,
                        "time": n.created_at.isoformat()} for n in recent]}


@router.post("/subscribe", status_code=201)
def subscribe(body: SubIn, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not service.configured():
        raise HTTPException(503, "Push alerts are not set up on the server (VAPID keys missing).")
    p256dh, auth = body.keys.get("p256dh"), body.keys.get("auth")
    if not p256dh or not auth or not body.endpoint.startswith("https://"):
        raise HTTPException(422, "Invalid push subscription.")
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=body.endpoint, p256dh=p256dh, auth=auth,
                               user_agent=request.headers.get("user-agent", "")[:300])
        db.add(sub)
    else:
        sub.p256dh, sub.auth, sub.failures = p256dh, auth, 0
    db.commit()
    audit(db, user.email, "push.subscribed")
    return {"ok": True}


@router.post("/unsubscribe")
def unsubscribe(body: EndpointIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    db.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    db.commit()
    audit(db, user.email, "push.unsubscribed")
    return {"ok": True}


@router.put("/settings")
def put_settings(body: SettingsIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = service.settings_row(db)
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    db.commit()
    audit(db, user.email, "push.settings", **body.model_dump())
    return {"settings": _settings(db)}


@router.post("/test")
def test(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not service.configured():
        raise HTTPException(503, "Push alerts are not set up on the server (VAPID keys missing).")
    if not db.scalar(select(func.count(PushSubscription.id))):
        raise HTTPException(409, "No device has alerts switched on yet.")
    key = f"test:{datetime.now(timezone.utc).isoformat()}"
    r = service.settings_row(db)
    old, r.risk_alerts = r.risk_alerts, True  # a test always goes out
    db.commit()
    service.send(db, "risk_alerts", key, "Test alert", "Alerts work on this device.", "/settings")
    r.risk_alerts = old
    db.commit()
    entry = db.scalar(select(NotificationLog).where(NotificationLog.key == key))
    return {"delivered": entry.delivered if entry else 0}
