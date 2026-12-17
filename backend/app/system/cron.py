"""Scheduled work for serverless hosting.

An external scheduler (cron-job.org, free) calls POST /api/cron/tick every few minutes with the secret.
Each tick: one trading cycle (manage positions, reconcile, new bars), alerts, then queued Lab jobs for the
rest of the time slice. A Postgres advisory lock guarantees two ticks never run a cycle at the same time.
"""
import hmac
import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.core.config import get_settings
from app.db.models import User
from app.db.session import get_db

router = APIRouter(tags=["cron"])
log = logging.getLogger("cron")
CYCLE_LOCK = 727_002
TICK_BUDGET = 240  # seconds of work per tick (the function limit is 300)


def _authorised(request: Request) -> bool:
    secret = get_settings().cron_secret
    if not secret:
        raise HTTPException(503, "Scheduler is disabled: set CRON_SECRET on the server.")
    auth = request.headers.get("authorization", "")
    given = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-cron-secret", "")
    given = given or request.query_params.get("key", "")
    return bool(given) and hmac.compare_digest(given.encode(), secret.encode())


@router.api_route("/api/cron/tick", methods=["GET", "POST"])
def tick(request: Request, db: Session = Depends(get_db)):
    if not _authorised(request):
        raise HTTPException(401, "Wrong scheduler secret.")
    started = time.monotonic()
    started_at = datetime.now(timezone.utc)
    out = {"cycle": None, "job_slices": 0}
    got = db.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": CYCLE_LOCK}).scalar()
    try:
        if got:
            from app.trading.cycle import run_cycle
            try:
                res = run_cycle(db)
                out["cycle"] = {"notes": res["notes"], "equity": res["account"]["equity"]}
            except Exception as e:  # report, never crash the scheduler
                db.rollback()
                log.exception("cycle failed")
                out["cycle"] = {"error": f"{type(e).__name__}: {e}"[:300]}
            try:
                from app.notify.service import after_cycle
                after_cycle(db, started_at)
            except Exception:
                db.rollback()
                log.exception("alerts failed")
        else:
            out["cycle"] = {"skipped": "another tick is already running a cycle"}
    finally:
        if got:
            db.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": CYCLE_LOCK})
            db.commit()
    from app.jobs import worker
    out["job_slices"] = worker.run_for(max(0.0, TICK_BUDGET - (time.monotonic() - started)))
    out["seconds"] = round(time.monotonic() - started, 1)
    return out


@router.post("/api/jobs/work")
def work(_: User = Depends(get_current_user)):
    """Called by the Lab page while a job is queued, so you see progress without waiting for the scheduler."""
    from app.jobs import worker
    return {"job_slices": worker.run_for(50)}
