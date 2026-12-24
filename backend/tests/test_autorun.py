"""The owner's Start/Stop switch for the server's own trading rounds."""
from datetime import datetime, timedelta, timezone

from app.core.config import get_settings
import pytest

from app.system import autorun, cron


@pytest.fixture(autouse=True)
def _server_can_run(monkeypatch):
    monkeypatch.setattr(get_settings(), "run_worker", True)  # tests run with RUN_WORKER=false


def test_switch_starts_off_and_only_the_owner_turns_it_on(client, auth):
    r = client.get("/api/admin/auto-run", headers=auth)
    assert r.status_code == 200 and r.json()["on"] is False
    on = client.put("/api/admin/auto-run", headers=auth, json={"on": True}).json()
    assert on["on"] is True and on["changed_by"] == "owner@example.com"
    off = client.put("/api/admin/auto-run", headers=auth, json={"on": False}).json()
    assert off["on"] is False
    assert client.get("/api/admin/auto-run").status_code == 401


def test_round_runs_only_while_on_and_not_twice(client, auth, monkeypatch):
    calls = []
    monkeypatch.setattr(cron, "run_tick", lambda db: (db.close(), calls.append(1))[1] or
                        {"cycles": {"1": {"notes": []}, "2": {"error": "x"}}, "seconds": 3.2, "waiting": 0})
    now = datetime.now(timezone.utc)
    assert autorun.run_round_if_due(now) is None and calls == []  # off: nothing runs
    client.put("/api/admin/auto-run", headers=auth, json={"on": True})
    assert autorun.run_round_if_due(now) is not None and calls == [1]
    assert autorun.run_round_if_due(now + timedelta(minutes=1)) is None  # not due yet
    assert autorun.run_round_if_due(now + timedelta(minutes=get_settings().auto_run_minutes)) is not None
    assert len(calls) == 2
    st = client.get("/api/admin/auto-run", headers=auth).json()
    assert "2 account(s) checked" in st["last_result"] and "1 with an error" in st["last_result"]
    client.put("/api/admin/auto-run", headers=auth, json={"on": False})
    assert autorun.run_round_if_due(now + timedelta(hours=1)) is None and len(calls) == 2


def test_refused_where_the_server_cannot_run_it(client, auth, monkeypatch):  # e.g. on Vercel
    monkeypatch.setattr(get_settings(), "run_worker", False)
    assert client.put("/api/admin/auto-run", headers=auth, json={"on": True}).status_code == 409


def test_due():
    now = datetime.now(timezone.utc)
    assert autorun.due(None, now, 5)
    assert not autorun.due(now - timedelta(minutes=2), now, 5)
    assert autorun.due(now - timedelta(minutes=5), now, 5)
