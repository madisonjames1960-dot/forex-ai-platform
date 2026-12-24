import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_owner
from app.calendar import service
from app.core.audit import audit
from app.db.models import User
from app.db.session import get_db
from app.intel.explain import explain_event

router = APIRouter(prefix="/api/calendar", tags=["calendar"])
log = logging.getLogger(__name__)


@router.get("")
def calendar(days: int = Query(7, ge=1, le=7), currency: str | None = None,
             db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    refresh = service.refresh(db, now)  # only calls the provider when due and within budget
    if refresh.get("reason") in ("error", "backoff"):
        log.warning("calendar refresh %s: %s", refresh.get("reason"), refresh.get("message"))
    ccys = [c.strip().upper() for c in currency.split(",")] if currency else None
    return {"configured": service.configured(), "refresh": refresh, "usage": service.usage(db, now),
            "events": [e | {"explained": explain_event(e)} for e in service.upcoming(db, now, days, ccys)],
            "server_time": now.isoformat(),
            "limits": ["The free calendar gives the forecast and the previous number, but not the actual result.",
                       "World events (wars, elections, trade disputes) aren't covered: no reliable free source is connected."]}


@router.post("/refresh")
def force_refresh(db: Session = Depends(get_db), user: User = Depends(require_owner)):
    now = datetime.now(timezone.utc)
    result = service.refresh(db, now, force=True)
    audit(db, user.email, "calendar.refresh", result=result.get("reason") or "ok")
    return {"refresh": result, "usage": service.usage(db, now)}
