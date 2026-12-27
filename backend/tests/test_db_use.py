"""Keeping Forex AI inside the database's free monthly allowance, and a clear answer when the database is down."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import OperationalError

from app.db.models import Candle, Job
from app.db.session import get_db
from app.jobs import queue
from app.lab import history
from app.main import app


@pytest.fixture
def db():
    gen = get_db()
    s = next(gen)
    yield s
    s.close()


def _candles(db, start, n, tf="H1", step=timedelta(hours=1), price=1.1):
    db.execute(Candle.__table__.insert(), [dict(instrument="EUR_USD", granularity=tf, time=start + i * step, open=price,
               high=price + 0.001, low=price - 0.001, close=price + 0.0005, volume=10, complete=True,
               source="oanda", spread=0.0001) for i in range(n)])
    db.commit()


def test_repeat_test_reads_only_recent_candles_and_matches_a_fresh_read(db):
    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    _candles(db, t0, 3000)
    start, end = t0, t0 + timedelta(hours=5000)
    first = history.load_frame(db, "EUR_USD", "H1", start, end)
    assert len(first) == 3000
    # new candles arrive; the kept copy is refreshed from its last 30 days only, and equals a fresh read
    _candles(db, t0 + timedelta(hours=3000), 24, price=1.2)
    second = history.load_frame(db, "EUR_USD", "H1", start, end)
    history.forget()
    fresh = history.load_frame(db, "EUR_USD", "H1", start, end)
    assert len(second) == 3024 and second.equals(fresh)
    # a caller changing its copy doesn't change the kept one
    second["open"] = 0.0
    assert history.load_frame(db, "EUR_USD", "H1", start, end)["open"].iloc[0] == pytest.approx(1.1)


def test_kept_copy_is_used_only_when_it_covers_the_period_and_is_cleared_by_a_download(db):
    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    _candles(db, t0, 500)
    later = history.load_frame(db, "EUR_USD", "H1", t0 + timedelta(hours=100), t0 + timedelta(hours=1000))
    assert len(later) == 400
    wider = history.load_frame(db, "EUR_USD", "H1", t0, t0 + timedelta(hours=1000))  # starts earlier: full read
    assert len(wider) == 500
    history.forget("EUR_USD", "H1")
    assert history._frames == {}


def test_coverage_is_kept_for_a_few_minutes_and_cleared_by_forget(db):
    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    _candles(db, t0, 10)
    assert history.coverage(db)[0]["candles"] == 10
    _candles(db, t0 + timedelta(hours=10), 5)
    assert history.coverage(db)[0]["candles"] == 10  # kept answer
    history.forget()
    assert history.coverage(db)[0]["candles"] == 15


def test_job_list_does_not_read_stored_results(client, auth, db):
    db.add(Job(kind="backtest", params={}, status="done", progress=1, result={"runs": ["x" * 1000] * 50},
               created_by="owner@example.com", user_id=1))
    db.commit()
    seen = []
    from sqlalchemy import event
    eng = db.get_bind()
    listener = lambda conn, cur, stmt, *a: seen.append(stmt)  # noqa: E731
    event.listen(eng, "before_cursor_execute", listener)
    try:
        r = client.get("/api/lab/jobs?limit=15", headers=auth)
    finally:
        event.remove(eng, "before_cursor_execute", listener)
    assert r.status_code == 200 and r.json()["jobs"][0]["status"] == "done" and "result" not in r.json()["jobs"][0]
    job_selects = [s for s in seen if "FROM jobs" in s]
    assert job_selects and all("jobs.result" not in s for s in job_selects)
    # the single-job view still shows the result
    jid = r.json()["jobs"][0]["id"]
    assert client.get(f"/api/lab/jobs/{jid}", headers=auth).json()["result"]["runs"]


def test_adding_a_job_wakes_the_worker(db):
    queue.wake.clear()
    queue.enqueue(db, "history_sync", {}, "owner@example.com")
    assert queue.wake.is_set()


class _DownSession:
    def execute(self, *a, **k):
        raise OperationalError("select 1", {}, Exception("Your project has exceeded the quota"))

    get = scalars = scalar = execute

    def rollback(self):
        pass

    def close(self):
        pass


def test_health_says_unavailable_when_the_database_is_down(client):
    def down():
        yield _DownSession()
    app.dependency_overrides[get_db] = down
    try:
        r = client.get("/api/health")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert r.status_code == 200 and r.json() == {"status": "unavailable", "reason": "database"}
    assert client.get("/api/health").json() == {"status": "ok"}


def test_requests_get_a_clear_503_when_the_database_is_down(client, auth):
    def down():
        yield _DownSession()
    app.dependency_overrides[get_db] = down
    try:
        r = client.get("/api/auth/me", headers=auth)
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert r.status_code == 503
    assert r.json()["code"] == "database_unavailable" and "maintenance" in r.json()["detail"]
