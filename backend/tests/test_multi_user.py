"""Two people on one platform: each sees and changes only their own data."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.core.tenant import NoUserError, as_user, bind
from app.db.models import BacktestRun, Job, PaperAccount, Position, RiskSettings, SystemState
from app.db.session import get_db
from app.trading import state as st
from tests import conftest
from tests.conftest import make_user
from tests.test_trading import fake  # noqa: F401
from tests.conftest import automatic

PW = "a-strong-pass-123"



@pytest.fixture(autouse=True)
def _auto_trading_approved(monkeypatch):
    """The outside timer trades only once the owner approves automatic trading (test_manual_trading.py covers off)."""
    from app.core.config import get_settings as _gs
    monkeypatch.setattr(_gs(), "auto_trading_allowed", True)

def login(client, email):
    r = client.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def two(client, auth):
    conftest.TEST_USER["id"] = None  # from here on, nothing acts as a default user
    bob_id = make_user("bob@example.com", role="user", name="Bob")
    owner_id = client.get("/api/auth/me", headers=auth).json()["id"]
    return {"owner": (owner_id, auth), "bob": (bob_id, login(client, "bob@example.com"))}


OPEN = []


@pytest.fixture(autouse=True)
def _close_sessions():
    yield
    while OPEN:  # a failed assert must not leave a session holding locks
        OPEN.pop().close()


def session():
    gen = get_db()
    s = next(gen)
    OPEN.append(s)
    return s


def add_position(uid, instrument="EUR_USD"):
    db = session()
    bind(db, uid)
    now = datetime.now(timezone.utc)
    p = Position(client_order_id=f"t-{uid}-{instrument}", strategy="x", version="1", instrument=instrument,
                 direction=1, units=1000, entry_price=1.1, stop=1.09, target=1.12, risk_usd=10, entry_spread=0.0001,
                 reason="test", opened_at=now, checked_until=now, status="open", simulated=True, broker="paper")
    db.add(p)
    db.commit()
    pid = p.id
    db.close()
    return pid


def test_unbound_session_cannot_write_owned_rows(two):
    db = session()
    db.add(RiskSettings())
    with pytest.raises(NoUserError):
        db.flush()
    db.rollback()
    db.close()


def test_settings_and_accounts_are_per_user(client, two):
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    s = client.get("/api/risk/settings", headers=oh).json()["settings"]
    s = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")} | {"max_open_positions": 1}
    assert client.put("/api/risk/settings", headers=oh, json=s).status_code == 200
    assert client.get("/api/risk/settings", headers=bh).json()["settings"]["max_open_positions"] != 1
    db = session()
    rows = db.execute(select(RiskSettings.user_id, RiskSettings.max_open_positions)
                      .execution_options(all_users=True)).all()
    assert sorted(r[0] for r in rows) == [oid, bid]
    with as_user(db, bid):
        assert st.paper_account(db).user_id == bid
        assert st.system_state(db).user_id == bid
    with as_user(db, oid):
        assert st.paper_account(db).user_id == oid
    assert db.scalar(select(func.count()).select_from(PaperAccount).execution_options(all_users=True)) == 2
    db.close()


def test_positions_are_hidden_and_untouchable(client, two):
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    pid = add_position(oid)
    assert len(client.get("/api/trading/positions?status=open", headers=oh).json()["items"]) == 1
    assert client.get("/api/trading/positions?status=open", headers=bh).json()["items"] == []
    r = client.post(f"/api/trading/positions/{pid}/close", headers=bh, json={"confirm": True})
    assert r.status_code == 404
    db = session()
    assert db.get(Position, pid) is not None  # unbound: still there
    with as_user(db, bid):
        assert db.get(Position, pid) is None
    db.close()


def test_jobs_and_runs_are_per_user(client, two):
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    db = session()
    with as_user(db, oid):
        j = Job(kind="backtest", params={}, created_by="owner@example.com", status="succeeded", progress=100)
        db.add(j)
        db.flush()
        r = BacktestRun(job_id=j.id, strategy="s", version="1", instrument="EUR_USD", timeframe="H1",
                        period_start=datetime.now(timezone.utc) - timedelta(days=9), period_end=datetime.now(timezone.utc),
                        params={}, costs={}, verdict="weak", summary={})
        db.add(r)
        db.commit()
        jid, rid = j.id, r.id
    db.close()
    assert client.get(f"/api/lab/jobs/{jid}", headers=oh).status_code == 200
    assert client.get(f"/api/lab/jobs/{jid}", headers=bh).status_code == 404
    assert client.get("/api/lab/jobs", headers=bh).json()["jobs"] == []
    assert client.get(f"/api/lab/runs/{rid}", headers=bh).status_code == 404
    assert client.post(f"/api/lab/jobs/{jid}/cancel", headers=bh).status_code == 409


def test_job_worker_saves_results_as_the_jobs_owner(client, two):
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    db = session()
    with as_user(db, bid):
        j = Job(kind="nothing-real", params={}, created_by="bob@example.com", status="queued", progress=0)
        db.add(j)
        db.commit()
        jid = j.id
    db.close()
    from app.jobs import worker
    worker.run_for(15)
    db = session()
    j = db.get(Job, jid)
    assert j.user_id == bid and j.status in ("failed", "succeeded")
    db.close()
    assert client.get(f"/api/lab/jobs/{jid}", headers=bh).status_code == 200
    assert client.get(f"/api/lab/jobs/{jid}", headers=oh).status_code == 404


def test_cron_runs_each_active_user_separately(client, two, monkeypatch, fake):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    for h in (oh, bh):
        assert client.post("/api/system/mode", headers=h, json={"mode": "paper"}).status_code == 200
        automatic(client, h)  # the owner's own switch: trades go out without a tap
    body = client.post("/api/cron/tick", headers={"Authorization": "Bearer s3cret-value"}).json()
    assert body["users"] == 2 and set(body["cycles"]) == {str(oid), str(bid)}
    db = session()
    beats = db.execute(select(SystemState.user_id, SystemState.runner_heartbeat_at)
                       .execution_options(all_users=True)).all()
    assert len(beats) == 2 and all(b[1] is not None for b in beats)
    db.close()


def test_owner_only_controls(client, two):
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    assert client.post("/api/calendar/refresh", headers=bh).status_code == 403
    r = client.post("/api/system/broker", headers=bh, json={"broker": "oanda_practice"})
    assert r.status_code == 409 and "Connect your broker" in r.json()["detail"]


def test_unverified_user_is_kept_out(client, auth):
    conftest.TEST_USER["id"] = None
    uid = make_user("new@example.com", role="user", name="New", verified=False)
    r = client.post("/api/auth/login", json={"email": "new@example.com", "password": PW})
    assert r.status_code == 403 and "approval" in r.json()["detail"]
    from app.core.security import create_access_token  # a sign-in made before the check still can't get in
    h = {"Authorization": f"Bearer {create_access_token(uid, 0)}"}
    r = client.get("/api/trading/positions", headers=h)
    assert r.status_code == 403 and "confirm your email" in r.json()["detail"]


def test_cron_runs_ask_me_first_users_even_with_trading_off(client, two, monkeypatch, fake):
    """'Ask me first' with trading off: the bot must still look for trades in the background to ask about
    (before this fix only users with trading on were run, so nothing ever appeared to approve)."""
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    (oid, oh), (bid, bh) = two["owner"], two["bob"]
    assert client.post("/api/trading/deployments", headers=oh,
                       json={"strategy": "always", "instrument": "EUR_USD", "your_choice": True}).status_code == 201
    r = client.post("/api/trade-ideas/find", headers=oh)  # owner: "Ask me first" on, trading off
    assert r.status_code == 200 and r.json().get("asking_until"), r.json()
    body = client.post("/api/cron/tick", headers={"Authorization": "Bearer s3cret-value"}).json()
    assert set(body["cycles"]) == {str(oid)}  # bob: trading off, not asking -> nothing to do
