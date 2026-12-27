"""A small job queue on PostgreSQL (no Redis on the free plan).

Jobs are claimed with SELECT ... FOR UPDATE SKIP LOCKED, so two workers never take the same job.
A running job writes a heartbeat; if the server sleeps or restarts, jobs with an old heartbeat are
put back in the queue (up to MAX_ATTEMPTS) instead of being lost.
"""
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import Job

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=3)


class JobCancelled(Exception):
    pass


class JobYield(Exception):
    """The time slice is used up. The job is put back in the queue and continues where it stopped."""


def now() -> datetime:
    return datetime.now(timezone.utc)


# Set when a job is added in this process, so the worker starts it at once instead of waiting for its next look.
wake = threading.Event()


def enqueue(db: Session, kind: str, params: dict, created_by: str) -> Job:
    job = Job(kind=kind, params=params, created_by=created_by, status="queued", progress=0)
    db.add(job)
    db.commit()
    wake.set()
    return job


def claim(db: Session) -> Job | None:
    job = db.scalars(select(Job).where(Job.status == "queued").order_by(Job.id)
                     .with_for_update(skip_locked=True).limit(1)).first()
    if job is None:
        db.rollback()
        return None
    t = now()
    job.status, job.started_at, job.heartbeat_at = "running", t, t
    job.attempts = (job.attempts or 0) + 1
    job.message = "Started"
    db.commit()
    return job


def recover_stale(db: Session) -> int:
    """Re-queue running jobs whose worker stopped (sleep/restart). Fail them after MAX_ATTEMPTS."""
    cutoff = now() - STALE_AFTER
    stale = db.scalars(select(Job).where(Job.status == "running", Job.heartbeat_at < cutoff)).all()
    for j in stale:
        if j.attempts >= MAX_ATTEMPTS:
            j.status, j.error, j.finished_at = "failed", "Stopped too many times (server restarts).", now()
        else:
            j.status, j.message = "queued", "Restarting after the server stopped"
    db.commit()
    return len(stale)


class JobContext:
    """Passed to handlers: report progress, check for cancellation, and pause when the time slice ends."""

    def __init__(self, db: Session, job: Job, deadline: float | None = None):
        import time as _t
        self.db, self.job_id = db, job.id
        self.params = dict(job.params or {})
        self.created_by = job.created_by
        self.partial = dict(job.result or {})  # saved progress from earlier slices
        self.deadline = deadline
        self._clock = _t.monotonic

    def time_left(self) -> float:
        return float("inf") if self.deadline is None else self.deadline - self._clock()

    def checkpoint(self, partial: dict, min_seconds: float = 20.0) -> None:
        """Save partial results; if less than `min_seconds` remain in this slice, pause the job."""
        self.partial = partial
        self.db.execute(update(Job).where(Job.id == self.job_id).values(result=partial, heartbeat_at=now()))
        self.db.commit()
        if self.time_left() < min_seconds:
            raise JobYield()

    def progress(self, fraction: float, message: str | None = None) -> None:
        values = {"progress": round(max(0.0, min(1.0, fraction)) * 100, 2), "heartbeat_at": now()}
        if message:
            values["message"] = message[:500]
        self.db.execute(update(Job).where(Job.id == self.job_id).values(**values))
        self.db.commit()
        status = self.db.scalar(select(Job.status).where(Job.id == self.job_id))
        if status == "cancelled":
            raise JobCancelled()


def requeue(db: Session, job_id: int) -> None:
    """Pause a job between slices: back to 'queued', and the pause does not count as a failed attempt."""
    db.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(
        status="queued", attempts=Job.attempts - 1, message="Paused between steps; continues automatically"))
    db.commit()


def finish(db: Session, job_id: int, result: dict) -> None:
    db.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(
        status="done", progress=100, result=result, finished_at=now(), message="Finished"))
    db.commit()


def fail(db: Session, job_id: int, error: str) -> None:
    db.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(
        status="failed", error=error[:2000], finished_at=now()))
    db.commit()


def cancel(db: Session, job_id: int) -> bool:
    r = db.execute(update(Job).where(Job.id == job_id, Job.status.in_(["queued", "running"])).values(
        status="cancelled", finished_at=now(), message="Cancelled by user"))
    db.commit()
    return r.rowcount > 0


def as_dict(j: Job, with_result: bool = False) -> dict:
    d = {"id": j.id, "kind": j.kind, "params": j.params, "status": j.status, "progress": float(j.progress or 0),
         "message": j.message, "error": j.error, "attempts": j.attempts,
         "created_at": j.created_at.isoformat() if j.created_at else None,
         "finished_at": j.finished_at.isoformat() if j.finished_at else None}
    if with_result:
        d["result"] = j.result
    return d
