"""Serverless web-app pieces: scheduler tick, pausable jobs, push alerts, watchlist, risk meter."""
import time
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import Job, NotificationLog, PushSubscription
from app.jobs import queue, worker
from app.lab import jobs as lab_jobs
from app.market_data import service as market
from app.market_data.adapters.oanda import OandaAdapter
from app.notify import service as notify
from app.trading.cycle import run_cycle
from tests.test_lab import history_transport
from tests.test_trading import NOW, db, fake, start_paper  # noqa: F401



@pytest.fixture(autouse=True)
def _auto_trading_approved(monkeypatch):
    """The outside timer trades only once the owner approves automatic trading (test_manual_trading.py covers off)."""
    from app.core.config import get_settings as _gs
    monkeypatch.setattr(_gs(), "auto_trading_allowed", True)

@pytest.fixture
def cron_secret(monkeypatch):
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    return "s3cret-value"


def test_tick_requires_secret(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "cron_secret", "")
    assert client.post("/api/cron/tick").status_code == 503
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    assert client.post("/api/cron/tick", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/api/cron/tick").status_code == 401


def test_tick_runs_cycle_and_jobs(client, auth, cron_secret, fake):
    r = client.post("/api/cron/tick", headers={"Authorization": f"Bearer {cron_secret}"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["users"] == 0 and body["job_slices"] == 0  # nobody is paper trading yet
    assert client.get(f"/api/cron/tick?key={cron_secret}").status_code == 200  # simple schedulers can use ?key=


def test_tick_skips_lab_jobs_unless_turned_on(client, auth, cron_secret, monkeypatch):
    from app.jobs import worker as w
    calls = []
    monkeypatch.setattr(w, "run_for", lambda s: calls.append(s) or 1)
    h = {"Authorization": f"Bearer {cron_secret}"}
    assert client.post("/api/cron/tick", headers=h).json()["job_slices"] == 0 and calls == []
    monkeypatch.setattr(get_settings(), "cron_runs_lab_jobs", True)
    assert client.post("/api/cron/tick", headers=h).json()["job_slices"] == 1 and len(calls) == 1


def test_backtest_pauses_and_resumes_without_redoing_work(client, auth, db, monkeypatch):
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    client.post("/api/lab/data/sync", headers=auth, json={"instruments": ["EUR_USD"], "years": 0.5})
    worker.run_once()
    monkeypatch.setattr(lab_jobs, "STEP_SECONDS", 10**9)  # force a pause after every finished test
    job = client.post("/api/lab/backtests", headers=auth,
                      json={"strategies": ["trend_following", "breakout", "momentum"], "instruments": ["EUR_USD"], "years": 1}).json()
    slices = 0
    while True:
        assert worker.run_once(time.monotonic() + 30)
        slices += 1
        db.expire_all()
        j = db.get(Job, job["id"])
        if j.status != "queued":
            break
        assert j.result["done"] and j.attempts == 0  # pauses don't count as failed attempts
    assert j.status == "done" and slices == 3
    assert len(j.result["runs"]) == 3 and len({r["strategy"] for r in j.result["runs"]}) == 3


def test_work_endpoint(client, auth):
    assert client.post("/api/jobs/work", headers=auth).json() == {"job_slices": 0}


# ---------------- push alerts ----------------

@pytest.fixture
def push(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "vapid_public_key", "BPublicKeyForTests")
    monkeypatch.setattr(s, "vapid_private_key", "private-for-tests")
    sent = []
    status = {"code": 201}

    def fake_sender(sub, payload):
        sent.append(payload)
        return status["code"]

    monkeypatch.setattr(notify, "_sender", fake_sender)
    return sent, status


def subscribe(client, auth):
    r = client.post("/api/push/subscribe", headers=auth,
                    json={"endpoint": "https://push.example/abc", "keys": {"p256dh": "pk", "auth": "ak"}})
    assert r.status_code == 201


def test_push_trade_alert_sent_once(client, auth, db, fake, push):
    sent, _ = push
    subscribe(client, auth)
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    notify.after_cycle(db, NOW)
    notify.after_cycle(db, NOW)  # same events again: no second alert
    opened = [p for p in sent if "Bought EUR/USD" in p]
    assert len(opened) == 1 and "pretend money" in opened[0] and "could lose about $" in opened[0]
    cfg = client.get("/api/push/config", headers=auth).json()
    assert cfg["devices"] == 1 and cfg["recent"][0]["delivered"] == 1


def test_push_settings_and_dead_subscription(client, auth, db, push):
    sent, status = push
    subscribe(client, auth)
    client.put("/api/push/settings", headers=auth, json={"trade_opened": True, "trade_closed": True, "risk_alerts": False, "ai_vetoes": False})
    assert notify.send(db, "risk_alerts", "k1", "t", "b") is False and sent == []
    status["code"] = 410  # browser dropped the subscription
    assert client.post("/api/push/test", headers=auth).json()["delivered"] == 0
    assert db.scalar(select(func.count(PushSubscription.id))) == 0
    assert client.post("/api/push/test", headers=auth).status_code == 409


def test_emergency_stop_sends_alert(client, auth, db, push):
    sent, _ = push
    subscribe(client, auth)
    client.post("/api/system/emergency-stop", headers=auth, json={"on": True})
    assert any("Emergency stop ON" in p for p in sent)
    assert db.scalar(select(func.count(NotificationLog.id))) == 1


def test_push_needs_server_keys(client, auth):
    r = client.post("/api/push/subscribe", headers=auth, json={"endpoint": "https://x/y", "keys": {"p256dh": "a", "auth": "b"}})
    assert r.status_code == 503 and client.get("/api/push/config", headers=auth).json()["configured"] is False


# ---------------- terminal data ----------------

def test_watchlist_and_risk_usage(client, auth, db, fake):
    w = client.get("/api/market/watchlist", headers=auth).json()["pairs"]
    assert len(w) == 7 and len(w[0]["spark"]) == 48 and w[0]["change_pct"] is not None
    r = client.get("/api/risk/usage", headers=auth).json()
    names = [m["name"] for m in r["meters"]]
    assert names == ["Daily loss", "Weekly loss", "Drawdown", "Open positions", "Open risk to stops"] and r["meters"][0]["pct"] == 0.0
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    r = client.get("/api/risk/usage", headers=auth).json()
    assert r["meters"][3]["used"] == 1 and {c["currency"] for c in r["currency_exposure"]} == {"EUR", "USD"}


def test_trade_alert_shows_tested_odds(client, auth, db, fake, push):
    from tests.test_trading import LAB_SUMMARY
    sent, _ = push
    subscribe(client, auth)
    start_paper(client, auth, db, summary=LAB_SUMMARY)
    run_cycle(db, NOW)
    notify.after_cycle(db, NOW)
    opened = [p for p in sent if "opened" in p]
    assert len(opened) == 1 and "won 52.1% of 140 trades, average +0.21R per trade" in opened[0]
