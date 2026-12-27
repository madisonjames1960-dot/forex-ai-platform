"""Background worker. Runs as a thread inside the API (free plan) or alone: `python -m app.jobs.worker`."""
import logging
import threading
import time
import traceback

from app.db.session import get_db
from app.core.tenant import bind
from app.jobs import queue

log = logging.getLogger("worker")
HANDLERS: dict = {}


def handler(kind: str):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn
    return deco


def run_once(deadline: float | None = None) -> bool:
    """Claim and run one job (or one slice of it). Returns False if the queue was empty."""
    gen = get_db()
    db = next(gen)
    try:
        queue.recover_stale(db)
        job = queue.claim(db)
        if job is None:
            return False
        bind(db, job.user_id)  # the job only sees and saves its owner's data
        ctx = queue.JobContext(db, job, deadline)
        fn = HANDLERS.get(job.kind)
        try:
            if fn is None:
                raise ValueError(f"Unknown job kind: {job.kind}")
            result = fn(ctx)
            queue.finish(db, job.id, result or {})
        except queue.JobCancelled:
            log.info("job %s cancelled", job.id)
        except queue.JobYield:
            queue.requeue(db, job.id)
        except Exception as e:  # report the failure on the job, keep the worker alive
            db.rollback()
            log.error("job %s failed: %s", job.id, traceback.format_exc())
            queue.fail(db, job.id, f"{type(e).__name__}: {e}")
        return True
    finally:
        db.close()


def run_for(seconds: float) -> int:
    """Serverless: work through queued jobs for up to `seconds`. Returns the number of slices run."""
    from app.lab import jobs  # noqa: F401  (registers handlers)
    deadline = time.monotonic() + seconds
    n = 0
    while time.monotonic() < deadline - 5:
        if not run_once(deadline):
            break
        n += 1
    return n


_stop = threading.Event()


IDLE_SECONDS = 120.0  # with nothing queued, look again this often. Jobs added on this server start at once
# (queue.wake). A query every few seconds would keep the database awake and use its free monthly allowance.


def loop(poll_seconds: float = IDLE_SECONDS) -> None:
    from app.lab import jobs  # noqa: F401  (registers handlers)
    while not _stop.is_set():
        try:
            if not run_once():
                queue.wake.wait(poll_seconds)
                queue.wake.clear()
        except Exception:
            log.error("worker loop error: %s", traceback.format_exc())
            _stop.wait(60)


def start_thread() -> threading.Thread:
    t = threading.Thread(target=loop, name="job-worker", daemon=True)
    t.start()
    return t


def stop() -> None:
    _stop.set()
    queue.wake.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("Worker running. Press Ctrl+C to stop.")
    try:
        loop()
    except KeyboardInterrupt:
        stop()
