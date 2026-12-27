"""Scheduled work for serverless hosting.

An external scheduler (cron-job.org, free) calls POST /api/cron/tick every few minutes with the secret.
Each tick: one trading cycle (manage positions, reconcile, new bars) and alerts. Queued Lab jobs run from the
tick only when CRON_RUNS_LAB_JOBS is on; otherwise they run while the Lab page is open (/api/jobs/work). A lease (app/db/lease.py) guarantees two ticks never run one user's cycle at the same time.
"""
import hmac
import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.core.config import get_settings
from app.db.models import User
from app.db.session import get_db

router = APIRouter(tags=["cron"])
log = logging.getLogger("cron")
CYCLE_LEASE = 280  # a user's cycle holds its lease at most this long (the function limit is 300 s)
TICK_BUDGET = 240  # seconds of work per tick (the function limit is 300)


def _authorised(request: Request) -> bool:
    secret = get_settings().cron_secret
    if not secret:
        raise HTTPException(503, "Scheduler is disabled: set CRON_SECRET on the server.")
    auth = request.headers.get("authorization", "")
    given = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-cron-secret", "")
    if not given and request.query_params.get("key"):
        # Older setups put the secret in the web address, where it can end up in logs. Still accepted so the
        # scheduler keeps working, but logged so the owner can move it to the Authorization header.
        log.warning("cron secret sent in the URL; move it to the Authorization: Bearer header")
        given = request.query_params.get("key", "")
    return bool(given) and hmac.compare_digest(given.encode(), secret.encode())


CYCLE_BUDGET = 170  # seconds for users' trading cycles; the rest of the tick works Lab jobs


def users_to_run(db: Session) -> list[int]:
    """Users with something for the cycle to do: trading on, "Ask me first" on (the bot must keep looking for
    trades to ask about, even with trading off), limit orders waiting, or positions still open.
    Least recently run first, so when there are many users each tick continues where the last one stopped."""
    from app.db.models import PendingOrder, Position, SystemState
    now = datetime.now(timezone.utc)
    active = select(SystemState.user_id).join(User, User.id == SystemState.user_id).where(
        User.is_active.is_(True),
        (SystemState.mode != "analysis_only") | (SystemState.ask_until.is_not(None) & (SystemState.ask_until > now)))
    open_pos = select(Position.user_id).where(Position.status == "open")
    pending = select(PendingOrder.user_id).where(PendingOrder.status.in_(("waiting", "placed")))
    ids = set(db.scalars(active.execution_options(all_users=True)).all())
    ids |= set(db.scalars(open_pos.execution_options(all_users=True)).all())
    ids |= set(db.scalars(pending.execution_options(all_users=True)).all())
    if not ids:
        return []
    last = dict(db.execute(select(SystemState.user_id, SystemState.runner_heartbeat_at)
                           .where(SystemState.user_id.in_(ids)).execution_options(all_users=True)).all())
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(ids, key=lambda u: (last.get(u) or epoch, u))


def run_user_cycle(user_id: int, started_at: datetime) -> dict:
    """One user's cycle in its own database session, under that user's own lock."""
    from app.core.tenant import bind
    from app.trading.cycle import run_cycle
    from app.db import lease
    gen = get_db()
    db = next(gen)
    name = f"cycle:{user_id}"
    try:
        owner = lease.acquire(db.get_bind(), name, CYCLE_LEASE)
        if not owner:
            return {"skipped": "already running"}
        bind(db, user_id)
        try:
            try:
                res = run_cycle(db)
                out = {"notes": res["notes"], "equity": res["account"]["equity"]}
            except Exception as e:  # report, never crash the scheduler or the other users
                db.rollback()
                log.exception("cycle failed for user %s", user_id)
                out = {"error": f"{type(e).__name__}: {e}"[:300]}
            try:
                from app.notify.service import after_cycle
                after_cycle(db, started_at)
            except Exception:
                db.rollback()
                log.exception("alerts failed for user %s", user_id)
            return out
        finally:
            bind(db, None)
            db.rollback()
            lease.release(db.get_bind(), name, owner)
    finally:
        db.close()


def run_tick(db: Session, only: set[int] | None = None) -> dict:
    """One round of scheduled work: the calendar, then every active user's trading cycle. Used by the outside
    timer (/api/cron/tick) and by the server's own rounds for users whose Start/Stop switch is on
    (app/system/autorun.py, which passes `only`: just those users)."""
    started = time.monotonic()
    started_at = datetime.now(timezone.utc)
    try:  # shared by everyone; refreshed here so it stays fresh even when nobody is trading
        from app.calendar import service as calendar
        calendar.refresh(db, started_at)
    except Exception:
        db.rollback()
        log.exception("calendar refresh failed")
    users = users_to_run(db)
    if only is not None:
        users = [u for u in users if u in only]
    db.close()
    results, waiting = {}, 0
    for uid in users:
        if time.monotonic() - started > CYCLE_BUDGET:
            waiting += 1  # their turn comes first on the next tick
            continue
        results[str(uid)] = run_user_cycle(uid, started_at)
    out = {"users": len(users), "cycles": results, "waiting": waiting, "job_slices": 0}
    if get_settings().cron_runs_lab_jobs:  # off by default; Lab jobs run while the Lab page is open
        from app.jobs import worker
        out["job_slices"] = worker.run_for(max(0.0, TICK_BUDGET - (time.monotonic() - started)))
    out["seconds"] = round(time.monotonic() - started, 1)
    return out


@router.api_route("/api/cron/tick", methods=["GET", "POST"])
def tick(request: Request, db: Session = Depends(get_db)):
    if not _authorised(request):
        raise HTTPException(401, "Wrong scheduler secret.")
    if not get_settings().auto_trading_allowed:  # manual trading: an outside timer never trades on its own
        return {"users": 0, "cycles": {}, "waiting": 0, "job_slices": 0, "skipped": "Automatic trading is off until the owner approves it."}
    return run_tick(db)


@router.post("/api/jobs/work")
def work(_: User = Depends(get_current_user)):
    """Called by the Lab page while a job is queued, so you see progress without waiting for the scheduler."""
    from app.jobs import worker
    return {"job_slices": worker.run_for(50)}
