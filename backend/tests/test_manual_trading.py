"""Manual trading until the owner approves automatic trading: no switch can start it, no timer trades on its own."""
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import SystemState
from app.db.session import get_db
from app.system import autorun
from tests.test_trading import allow_unknown_calendar, db, fake, promising_run  # noqa: F401


@pytest.fixture(autouse=True)
def _server_can_run(monkeypatch):
    monkeypatch.setattr(get_settings(), "run_worker", True)
    monkeypatch.setattr(get_settings(), "cron_secret", "tick-secret")
    assert get_settings().auto_trading_allowed is False  # the default: not approved


def test_start_is_refused_and_the_page_shows_it_locked(client, auth):
    r = client.put("/api/trading/auto-run", headers=auth, json={"on": True})
    assert r.status_code == 409 and "until the owner approves" in r.json()["detail"]
    assert client.put("/api/trading/auto-run", headers=auth, json={"on": False}).status_code == 200  # Stop always works
    runner = client.get("/api/trading/overview", headers=auth).json()["runner"]
    assert runner["auto_run_locked"] is True and runner["auto_run_on"] is False


def test_a_switch_left_on_runs_nothing_and_is_turned_off(client, auth):
    client.get("/api/trading/overview", headers=auth)  # makes the owner's settings row
    gen = get_db()
    db = next(gen)
    db.execute(SystemState.__table__.update().values(auto_run_on=True))
    db.commit()
    assert autorun.users_on(db) == set() and autorun.run_round_if_due() is None
    assert autorun.switch_all_off() >= 1
    assert db.scalars(select(SystemState.auto_run_on).execution_options(all_users=True)).all() == [False]
    db.close()


def test_outside_timer_never_trades(client, auth, monkeypatch):
    from app.system import cron
    monkeypatch.setattr(cron, "run_tick", lambda *a, **k: pytest.fail("the timer must not run trading cycles"))
    r = client.post("/api/cron/tick", headers={"Authorization": "Bearer tick-secret"})
    assert r.status_code == 200 and r.json()["skipped"].startswith("Automatic trading is off")


def test_a_check_you_ask_for_still_works(client, auth):
    r = client.post("/api/trading/cycle", headers=auth)
    assert r.status_code == 200


def test_nobody_can_switch_off_their_own_approval(client, auth):
    r = client.post("/api/trading/automatic", headers=auth, json={"on": True, "confirm": "I want automatic trades"})
    assert r.status_code == 409 and "your own Approve" in r.json()["detail"]
    body = client.get("/api/trade-ideas", headers=auth).json()
    assert body["approval_required"] is True and body["automatic"] is False and body["automatic_locked"] is True


def test_a_trade_found_waits_for_approve_even_if_automatic_was_left_on(client, auth, db, fake):
    from sqlalchemy import func, select
    from app.db.models import Position, TradeIdea
    from app.trading import state as st
    from app.trading.cycle import run_cycle
    from tests.test_approval import paper_with_strategy
    from tests.test_trading import NOW
    paper_with_strategy(client, auth, db)
    st.system_state(db).auto_approve = True  # left on from before
    db.commit()
    run_cycle(db, NOW)
    assert db.scalar(select(func.count()).select_from(Position)) == 0
    assert db.scalar(select(func.count()).select_from(TradeIdea)) == 1
