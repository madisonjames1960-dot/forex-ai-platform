"""Job queue, history download (paging + resume), backtest jobs and Lab endpoints."""
from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import pytest
from sqlalchemy import func, select

from app.db.models import Candle, Job
from app.db.session import get_db
from app.jobs import queue, worker
from app.lab import history
from app.lab import jobs as _handlers  # noqa: F401  (registers handlers)
from app.market_data import service as market
from app.market_data.adapters.oanda import OandaAdapter, parse_time


@pytest.fixture
def db():
    gen = get_db()
    s = next(gen)
    yield s
    s.close()


def fmt(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


def history_transport(requests):
    """OANDA-format H1 history with bid/ask. Deterministic prices from the timestamp."""
    def handler(req: httpx.Request):
        p = req.url.params
        requests.append(dict(p))
        assert p["price"] == "MBA"
        t = parse_time(p["from"]).replace(minute=0, second=0, microsecond=0)
        if p.get("includeFirst") == "false":
            t += timedelta(hours=1)
        now = datetime.now(timezone.utc)
        out = []
        while len(out) < int(p["count"]) and t < now - timedelta(hours=1):
            if t.weekday() != 5:  # skip Saturdays (simple weekend)
                k = t.timestamp() / 3600
                mid = 1.1 + 0.01 * np.sin(k / 50) + 0.002 * np.sin(k / 7)
                o, c = mid, mid + 0.0004 * np.sin(k)
                out.append({"time": fmt(t), "volume": 50, "complete": True,
                            "mid": {"o": f"{o:.5f}", "h": f"{max(o, c) + 0.0006:.5f}", "l": f"{min(o, c) - 0.0006:.5f}", "c": f"{c:.5f}"},
                            "bid": {"o": f"{o - 0.00006:.5f}"}, "ask": {"o": f"{o + 0.00006:.5f}"}})
            t += timedelta(hours=1)
        return httpx.Response(200, json={"candles": out})
    return httpx.MockTransport(handler)


def test_queue_claim_cancel_and_stale_recovery(db):
    j1 = queue.enqueue(db, "noop", {}, "me")
    j2 = queue.enqueue(db, "noop", {}, "me")
    got = queue.claim(db)
    assert got.id == j1.id and got.status == "running" and got.attempts == 1
    assert queue.cancel(db, j2.id) and not queue.cancel(db, j2.id)
    # simulate a server that went to sleep mid-job
    got.heartbeat_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.commit()
    assert queue.recover_stale(db) == 1
    db.refresh(got)
    assert got.status == "queued"
    for _ in range(queue.MAX_ATTEMPTS - 1):
        g = queue.claim(db)
        g.heartbeat_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        db.commit()
        queue.recover_stale(db)
    db.refresh(got)
    assert got.status == "failed" and "too many" in got.error.lower()


def test_unknown_job_kind_fails_cleanly(db):
    j = queue.enqueue(db, "mystery", {}, "me")
    assert worker.run_once()
    db.refresh(j)
    assert j.status == "failed" and "Unknown job kind" in j.error


def test_history_sync_pages_stores_spread_and_resumes(db, monkeypatch):
    reqs = []
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport(reqs)))
    monkeypatch.setattr(history, "PAGE", 1000)
    j = queue.enqueue(db, "history_sync", {"instruments": ["EUR_USD"], "timeframe": "H1", "years": 0.5}, "me")
    assert worker.run_once()
    db.refresh(j)
    assert j.status == "done", j.error
    n = db.scalar(select(func.count()).select_from(Candle).where(Candle.instrument == "EUR_USD"))
    with_spread = db.scalar(select(func.count(Candle.spread)).where(Candle.instrument == "EUR_USD"))
    assert n > 3000 and with_spread == n and len(reqs) >= 4
    assert all(r["includeFirst"] == "false" for r in reqs[1:])
    # second sync resumes from the last stored candle instead of downloading everything again
    reqs.clear()
    queue.enqueue(db, "history_sync", {"instruments": ["EUR_USD"], "timeframe": "H1", "years": 0.5}, "me")
    worker.run_once()
    assert len(reqs) == 1
    assert db.scalar(select(func.count()).select_from(Candle).where(Candle.instrument == "EUR_USD")) == n


def test_backtest_job_end_to_end(client, auth, db):
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    r = client.post("/api/lab/data/sync", headers=auth, json={"instruments": ["EUR_USD"], "years": 0.5})
    assert r.status_code == 202
    assert client.post("/api/lab/data/sync", headers=auth, json={"instruments": ["EUR_USD"]}).status_code == 409
    worker.run_once()
    cov = client.get("/api/lab/data", headers=auth).json()["coverage"]
    assert cov[0]["instrument"] == "EUR_USD" and cov[0]["candles"] > 3000

    body = {"strategies": ["trend_following", "london_breakout"], "instruments": ["EUR_USD", "GBP_USD"], "years": 1}
    job = client.post("/api/lab/backtests", headers=auth, json=body).json()
    worker.run_once()
    res = client.get(f"/api/lab/jobs/{job['id']}", headers=auth).json()
    assert res["status"] == "done", res["error"]
    runs = res["result"]["runs"]
    assert len(runs) == 2 and all(r["instrument"] == "EUR_USD" for r in runs)
    assert "on GBP/USD: only 0 1-hour candles" in res["result"]["notes"][0]
    assert "not a guarantee" in res["result"]["label"]
    detail = client.get(f"/api/lab/runs/{runs[0]['run_id']}", headers=auth).json()
    assert detail["verdict"] in ("rejected", "weak", "promising", "insufficient_trades")
    assert "out_of_sample" in detail["summary"] and detail["summary"]["equity_full"]


def test_lab_input_validation(client, auth):
    assert client.post("/api/lab/backtests", headers=auth, json={"strategies": ["magic"], "instruments": ["EUR_USD"]}).status_code == 422
    assert client.post("/api/lab/backtests", headers=auth, json={"strategies": ["breakout"], "instruments": ["DOGE_USD"]}).status_code == 422
    assert client.post("/api/lab/backtests", headers=auth, json={"strategies": ["breakout"], "instruments": ["EUR_USD"], "risk_pct": 5}).status_code == 422
    assert client.post("/api/lab/data/sync", headers=auth, json={"instruments": ["EUR_USD"]}).status_code == 503  # no provider
    assert len(client.get("/api/lab/strategies", headers=auth).json()["strategies"]) == 8
    assert client.post("/api/lab/jobs/999/cancel", headers=auth).status_code == 409


def test_history_sync_pauses_when_the_broker_says_slow_down_and_resumes(db, monkeypatch):
    """Gold comes from the user's own broker feed (Exness), which limits requests: a slow-down pauses the job
    with what it saved, and the next slice carries on. It must not fail."""
    from datetime import datetime, timedelta, timezone
    from app.execution.oanda_broker import BrokerUncertain
    from app.market_data.base import Bar
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    monkeypatch.setattr(history, "PAUSE_BETWEEN_PAGES", 0)
    monkeypatch.setattr(history, "RATE_WAIT", 0)  # no time limit here: it waits out the pause and retries
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)

    class Feed:
        feed_key, page_size, name, calls, refused = 7, 500, "exness_practice", 0, False

        def get_candles_page(self, inst, tf, start, count, include_first=True):
            Feed.calls += 1
            if Feed.calls == 3 and not Feed.refused:
                Feed.refused = True
                raise BrokerUncertain("Exness asked us to slow down (too many requests); pausing 60 s.")
            t0 = start if include_first else start + timedelta(hours=1)
            out = [Bar(t0 + timedelta(hours=k), 2650, 2651, 2649, 2650.5, 1, True, 0.3) for k in range(count)]
            return [b for b in out if b.time < end]

    monkeypatch.setattr(market, "adapter_for", lambda db, inst: Feed())
    j = queue.enqueue(db, "history_sync", {"instruments": ["XAU_USD"], "timeframe": "H1", "years": 0.5}, "me")
    assert worker.run_once()
    db.refresh(j)
    assert j.status != "failed", j.error  # paused, not failed
    for _ in range(5):
        if j.status == "done":
            break
        worker.run_once()
        db.refresh(j)
    assert j.status == "done", (j.status, j.error)
    n = db.scalar(select(func.count()).select_from(Candle).where(Candle.instrument == "XAU_USD"))
    assert n >= 24 * 180 - 48, (n, Feed.calls, j.result)


def test_history_sync_in_a_time_slice_pauses_and_keeps_its_place(db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import pytest as _pt
    from app.execution.oanda_broker import BrokerUncertain
    from app.jobs.queue import JobYield
    from app.market_data.base import Bar
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    monkeypatch.setattr(history, "PAUSE_BETWEEN_PAGES", 0)

    class Feed:
        feed_key, page_size, name, calls = 7, 500, "exness_practice", 0

        def get_candles_page(self, inst, tf, start, count, include_first=True):
            Feed.calls += 1
            if Feed.calls == 2:
                raise BrokerUncertain("Exness asked us to slow down")
            return [Bar(start + timedelta(hours=k), 2650, 2651, 2649, 2650.5, 1, True, 0.3) for k in range(count)]

    class Ctx:  # a serverless slice with 20 seconds left
        partial: dict = {}
        saved_partial: dict = {}

        def progress(self, *a):
            pass

        def time_left(self):
            return 20.0

        def checkpoint(self, partial, min_seconds=20.0):
            Ctx.saved_partial = partial

    monkeypatch.setattr(market, "adapter_for", lambda db, inst: Feed())
    with _pt.raises(JobYield):
        history.sync(Ctx(), db, ["XAU_USD"], "H1", 0.5)
    assert Ctx.saved_partial["saved"] == {"XAU_USD": 500} and Feed.calls == 2
    assert "XAU_USD" in Ctx.saved_partial["cursor"]  # the exact point to carry on from


def test_history_with_a_hole_in_the_middle_is_downloaded_again(db, monkeypatch):
    """An old block plus recent candles (with nothing between) must not count as complete history."""
    from datetime import datetime, timedelta, timezone
    from app.market_data.base import Bar
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    monkeypatch.setattr(history, "PAUSE_BETWEEN_PAGES", 0)
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    old = end - timedelta(days=180)
    market.store_bars(db, "XAU_USD", "H1", [Bar(old + timedelta(hours=k), 1, 1, 1, 1, 1, True, 0.3) for k in range(100)], "x")
    market.store_bars(db, "XAU_USD", "H1", [Bar(end - timedelta(hours=k), 1, 1, 1, 1, 1, True, 0.3) for k in range(1, 100)], "x")
    db.commit()
    asked = []

    class Feed:
        feed_key, page_size, name = 7, 1000, "exness_practice"

        def get_candles_page(self, inst, tf, start, count, include_first=True):
            asked.append(start)
            out = [Bar(start + timedelta(hours=k), 2650, 2651, 2649, 2650.5, 1, True, 0.3) for k in range(count)]
            return [b for b in out if b.time < end]

    class Ctx:
        partial: dict = {}

        def progress(self, *a):
            pass

    monkeypatch.setattr(market, "adapter_for", lambda db, inst: Feed())
    history.sync(Ctx(), db, ["XAU_USD"], "H1", 0.5)
    assert asked and asked[0] < old + timedelta(days=7)  # started from the beginning, not from the newest candle
    n = db.scalar(select(func.count()).select_from(Candle).where(Candle.instrument == "XAU_USD"))
    assert n >= 24 * 180 - 48
