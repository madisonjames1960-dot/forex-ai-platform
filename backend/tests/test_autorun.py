"""Each user's own Start/Stop switch for the server's trading rounds."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import get_settings
from app.system import autorun, cron
from tests import conftest

PW = "a-strong-pass-123"


@pytest.fixture(autouse=True)
def _server_can_run(monkeypatch):
    monkeypatch.setattr(get_settings(), "run_worker", True)  # tests run with RUN_WORKER=false
    monkeypatch.setattr(get_settings(), "auto_trading_allowed", True)  # these tests are about the approved switch


def _friend(client, auth):
    conftest.TEST_USER["id"] = None
    client.post("/api/auth/register", json={"name": "Ann", "email": "ann@example.com", "password": PW})
    ann = next(u for u in client.get("/api/admin/users", headers=auth).json()["users"] if u["email"] == "ann@example.com")
    client.post(f"/api/admin/users/{ann['id']}/approve", headers=auth)
    tok = client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW}).json()["access_token"]
    return ann["id"], {"Authorization": f"Bearer {tok}"}


def test_each_person_switches_only_their_own_account(client, auth, monkeypatch):
    ann_id, ann = _friend(client, auth)
    calls = []
    monkeypatch.setattr(cron, "run_tick", lambda db, only=None: (db.close(), calls.append(set(only)))[1] or
                        {"cycles": {str(u): {"notes": []} for u in only}, "seconds": 1.0, "waiting": 0})
    now = datetime.now(timezone.utc)
    assert autorun.run_round_if_due(now) is None and calls == []  # everyone off: nothing runs, the server can sleep

    r = client.put("/api/trading/auto-run", headers=ann, json={"on": True})
    assert r.status_code == 200 and r.json()["on"] is True
    assert client.get("/api/trading/overview", headers=auth).json()["runner"]["auto_run_on"] is False  # owner untouched
    assert autorun.run_round_if_due(now) is not None and calls == [{ann_id}]  # only Ann's account
    assert autorun.run_round_if_due(now + timedelta(minutes=1)) is None  # not due yet

    me = client.get("/api/auth/me", headers=auth).json()["id"]
    client.put("/api/trading/auto-run", headers=auth, json={"on": True})
    assert autorun.run_round_if_due(now + timedelta(minutes=get_settings().auto_run_minutes)) is not None
    assert calls[-1] == {ann_id, me}

    client.put("/api/trading/auto-run", headers=ann, json={"on": False})
    client.put("/api/trading/auto-run", headers=auth, json={"on": False})
    assert autorun.run_round_if_due(now + timedelta(hours=1)) is None and len(calls) == 2


def test_blocked_user_is_not_run(client, auth, monkeypatch):
    ann_id, ann = _friend(client, auth)
    client.put("/api/trading/auto-run", headers=ann, json={"on": True})
    client.post(f"/api/admin/users/{ann_id}/active", headers=auth, json={"active": False})
    from app.db.session import get_db
    db = next(get_db())
    try:
        assert autorun.users_on(db) == set()
    finally:
        db.close()


def test_tick_only_runs_the_listed_users(client, auth, monkeypatch):
    ann_id, _ = _friend(client, auth)
    monkeypatch.setattr(cron, "users_to_run", lambda db: [1, ann_id, 99])
    ran = []
    monkeypatch.setattr(cron, "run_user_cycle", lambda uid, at: ran.append(uid) or {"notes": []})
    from app.db.session import get_db
    cron.run_tick(next(get_db()), only={ann_id})
    assert ran == [ann_id]


def test_refused_where_the_server_cannot_run_it(client, auth, monkeypatch):  # e.g. on Vercel
    monkeypatch.setattr(get_settings(), "run_worker", False)
    assert client.put("/api/trading/auto-run", headers=auth, json={"on": True}).status_code == 409
    assert client.put("/api/trading/auto-run", json={"on": True}).status_code == 401


def test_due():
    now = datetime.now(timezone.utc)
    assert autorun.due(None, now, 5)
    assert not autorun.due(now - timedelta(minutes=2), now, 5)
    assert autorun.due(now - timedelta(minutes=5), now, 5)
