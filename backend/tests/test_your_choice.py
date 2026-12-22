"""The owner can switch on any strategy by choice (not proven): it trades on paper/demo/signals, never real money."""
from sqlalchemy import select

from app.core.tenant import as_user
from app.db.models import Decision, Position, StrategyDeployment
from app.db.session import get_db
from app.trading.cycle import run_cycle
from tests import conftest
from tests.test_brokers import ANN_TOKEN, PW, connect, oanda_accounts, user  # noqa: F401
from tests.test_live import LIVE_ACCOUNT, _live_account, live_switch, starter_limits  # noqa: F401
from tests.test_plan import THIN
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic


def test_switch_on_by_choice_needs_the_flag_and_is_marked(client, auth, db, fake):  # noqa: F811
    body = {"strategy": "always", "instrument": "EUR_USD"}
    r = client.post("/api/trading/deployments", headers=auth, json=body)
    assert r.status_code == 409 and "by your choice" in r.json()["detail"]  # never tested: needs your choice
    r = client.post("/api/trading/deployments", headers=auth, json=body | {"your_choice": True})
    assert r.status_code == 201 and r.json()["your_choice"] is True and "never" not in (r.json()["note"] or "")[:0]
    dep = db.scalars(select(StrategyDeployment)).one()
    assert dep.owner_choice and dep.backtest_run_id is None and dep.params == {}
    ov = client.get("/api/trading/overview", headers=auth).json()
    assert ov["deployments"][0]["owner_choice"] is True
    # a weak Lab result: still only by choice; it uses the Lab's settings
    promising_run(db, verdict="weak")
    assert client.post("/api/trading/deployments", headers=auth, json=body).status_code == 409
    r = client.post("/api/trading/deployments", headers=auth, json=body | {"your_choice": True})
    db.refresh(dep)
    assert r.status_code == 201 and dep.owner_choice and dep.backtest_run_id is not None
    # once it passes, switching on again makes it a normal (proven) strategy
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json=body).json()["your_choice"] is False
    db.refresh(dep)
    assert not dep.owner_choice
    ch = client.get("/api/trading/choosable", headers=auth).json()
    keys = {s["strategy"]: s for s in ch["strategies"]}
    assert keys["slp"]["live_ok"] is True and keys["always"]["verdicts"]["EUR_USD"] == "promising"


def test_by_choice_trades_on_paper_labelled_your_choice(client, auth, db, fake):  # noqa: F811
    assert client.post("/api/trading/deployments", headers=auth,
                       json={"strategy": "always", "instrument": "EUR_USD", "your_choice": True}).status_code == 201
    allow_unknown_calendar(client, auth)
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    run_cycle(db, NOW)
    pos = db.scalars(select(Position)).all()
    d = db.scalars(select(Decision)).one()
    assert len(pos) == 1 and pos[0].simulated and d.outcome == "approved"
    assert d.proposal["plan"]["verdict"] == "YOUR CHOICE" and "Practice by your choice" in d.proposal["plan"]["verdict_reason"]


def test_by_choice_never_trades_real_money(client, auth, fake, oanda_accounts, live_switch, monkeypatch):  # noqa: F811
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    me = client.get("/api/auth/me", headers=ann).json()["id"]
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "real money"}).status_code == 200
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    # even with "real money before proof" switched on
    assert client.post("/api/system/real-unproven", headers=ann, json={"password": PW, "confirm_text": "MY RISK", "on": True}).status_code == 200
    s = next(get_db())
    with as_user(s, me):
        promising_run(s, verdict="weak", summary=THIN)  # has unseen-data results, but did not pass
    s.close()
    assert client.post("/api/trading/deployments", headers=ann,
                       json={"strategy": "always", "instrument": "EUR_USD", "your_choice": True}).status_code == 201
    allow_unknown_calendar(client, ann)
    client.post("/api/system/mode", headers=ann, json={"mode": "paper"})
    automatic(client, ann)  # the owner's own switch: trades go out without a tap
    client.post("/api/system/new-trades", headers=ann, json={"on": True})
    import app.trading.state as st_mod
    monkeypatch.setattr(st_mod, "demo_record", lambda *a, **k: (True, "Demo record: 25 trades, +0.30R per trade."))
    s = next(get_db())
    with as_user(s, me):
        run_cycle(s, NOW)
        d = s.scalars(select(Decision).order_by(Decision.id.desc())).first()
        assert d.outcome == "no_edge" and "never real money" in d.reason
    s.close()
    assert len(oanda_accounts["ann"].open()) == 0  # nothing reached the broker
