"""Real money: built, but off unless the server switch is on AND the user unlocks it with password + phrase.
Open real trades are always managed and can be closed, even after real money is switched off."""
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.tenant import as_user
from app.db.models import Position
from app.db.session import get_db
from app.trading.cycle import run_cycle
from tests import conftest
from tests.test_brokers import ANN_ACCOUNT, ANN_TOKEN, PW, connect, oanda_accounts, user  # noqa: F401
from tests.test_trading import NOW, PROVEN_SUMMARY, allow_unknown_calendar, fake, promising_run  # noqa: F401
from tests.conftest import automatic

LIVE_ACCOUNT = "001-001-1111111-001"


@pytest.fixture
def live_switch(monkeypatch):
    def set_(on: bool):
        monkeypatch.setattr(get_settings(), "live_trading_enabled", on)
    set_(False)
    return set_


def starter_limits(client, h, risk=0.25, daily=1.0):
    s = client.get("/api/risk/settings", headers=h).json()["settings"]
    s = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")} | {"risk_per_trade_pct": risk, "max_daily_loss_pct": daily}
    assert client.put("/api/risk/settings", headers=h, json=s).status_code == 200


def _live_account(oanda_accounts, monkeypatch):
    # The fake OANDA knows Ann's token with the live account number too.
    from app.execution.oanda_broker import OandaBroker
    init = OandaBroker.__init__

    def live_init(self, db, token, account_id, environment="practice", transport=None, timeout=10.0, allow_live=False):
        init(self, db, token, ANN_ACCOUNT if account_id == LIVE_ACCOUNT else account_id, environment, transport, timeout, allow_live)
    monkeypatch.setattr(OandaBroker, "__init__", live_init)


def test_real_money_is_off_by_default(client, auth, oanda_accounts, live_switch, monkeypatch):
    conftest.TEST_USER["id"] = None
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    assert connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").status_code == 403
    r = client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "REAL MONEY"})
    assert r.status_code == 403
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": 1}).status_code == 403
    st = client.get("/api/system/status", headers=ann).json()
    assert st["live_trading_available"] is False and st["live_unlocked"] is False


def test_unlock_needs_password_and_phrase(client, auth, oanda_accounts, live_switch, monkeypatch):
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    aid = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    # Not unlocked yet: can't switch to it
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": aid}).status_code == 403
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "yes"}).status_code == 422
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": "wrong", "confirm_text": "REAL MONEY"}).status_code == 403
    for _ in range(4):
        client.post("/api/system/live-unlock", headers=ann, json={"password": "wrong", "confirm_text": "REAL MONEY"})
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "REAL MONEY"}).status_code == 429


def test_live_trades_then_switch_off_keeps_managing(client, auth, fake, oanda_accounts, live_switch, monkeypatch):
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    me = client.get("/api/auth/me", headers=ann).json()["id"]
    demo = connect(client, ann, ANN_ACCOUNT, ANN_TOKEN).json()["id"]
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    # A demo account can't be picked as real money, nor the other way round
    r = client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "real money"})
    assert r.status_code == 200 and client.get("/api/brokers", headers=ann).json()["live_unlocked"] is True
    r = client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live})
    assert r.status_code == 403 and "0.25%" in r.json()["detail"]  # default 0.5% risk is too high for real money
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": demo}).status_code == 409
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_practice", "account": live}).status_code == 409
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    db = next(get_db())
    with as_user(db, me):
        promising_run(db, summary=PROVEN_SUMMARY)  # real money needs a statistically proven edge (trade plan)
    db.close()
    assert client.post("/api/trading/deployments", headers=ann, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, ann)
    client.post("/api/system/mode", headers=ann, json={"mode": "paper"})
    automatic(client, ann)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=ann, json={"on": True}).status_code == 200
    # Phase G: without a demo record, real money is refused by the risk engine (nothing reaches the broker)
    db = next(get_db())
    with as_user(db, me):
        run_cycle(db, NOW)
        from app.db.models import Decision, StrategyDeployment
        d = db.scalars(select(Decision).order_by(Decision.id.desc())).first()
        assert d.outcome == "rejected" and "demo trades" in d.reason
        for dep in db.scalars(select(StrategyDeployment)).all():
            dep.last_bar_time = None  # let the same bar be tried again
        db.commit()
    db.close()
    assert len(oanda_accounts["ann"].open()) == 0
    import app.trading.state as st_mod
    monkeypatch.setattr(st_mod, "demo_record", lambda *a, **k: (True, "Demo record: 25 trades, +0.30R per trade."))
    db = next(get_db())
    with as_user(db, me):
        run_cycle(db, NOW)
    db.close()
    assert len(oanda_accounts["ann"].open()) == 1
    db = next(get_db())
    assert db.execute(select(Position.broker).execution_options(all_users=True)).scalar() == "oanda_live"
    db.close()
    assert "REAL-MONEY" in client.get("/api/trading/overview", headers=ann).json()["label"]

    # The owner switches the server off: no new real trades, but the open one is still managed and closable.
    live_switch(False)
    assert client.post("/api/system/new-trades", headers=ann, json={"on": True}).status_code == 403
    db = next(get_db())
    with as_user(db, me):
        out = run_cycle(db, NOW)
        from app.execution.oanda_broker import OandaBroker
        from app.brokers.service import current_oanda
        from app.execution.oanda_broker import BrokerRejected
        b = current_oanda(db)
        assert isinstance(b, OandaBroker) and b.live
        with pytest.raises(BrokerRejected):
            b.open(client_order_id="fxai-x1", instrument="EUR_USD", direction=1, units=1000, stop=1.0,
                   target=None, quote={"bid": 1.1, "ask": 1.1001}, meta={}, now=NOW)
    db.close()
    assert any("Real-money trading is switched off" in n for n in out["notes"])
    assert len(oanda_accounts["ann"].open()) == 1  # nothing new opened
    pid = client.get("/api/trading/positions?status=open", headers=ann).json()["items"][0]["id"]
    assert client.post(f"/api/trading/positions/{pid}/close", headers=ann, json={"confirm": True}).status_code == 200
    assert len(oanda_accounts["ann"].open()) == 0


def test_lock_goes_back_to_paper(client, auth, oanda_accounts, live_switch, monkeypatch):
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "REAL MONEY"})
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    r = client.post("/api/system/live-lock", headers=ann)
    assert r.json() == {"live_unlocked": False, "broker": "paper"}
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 403


def test_problem_on_real_money_pulls_the_emergency_stop(client, auth, oanda_accounts, live_switch, monkeypatch):
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    me = client.get("/api/auth/me", headers=ann).json()["id"]
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "REAL MONEY"})
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    # A trade appears at OANDA that the platform didn't make
    oanda_accounts["ann"].trades["9"] = {"id": "9", "instrument": "EUR_USD", "price": 1.1, "units": 1000, "state": "OPEN",
                                         "openTime": "2026-01-05T10:00:00Z", "unrealizedPL": 0.0, "cid": "", "comment": "",
                                         "sl": None, "tp": None}
    db = next(get_db())
    with as_user(db, me):
        run_cycle(db, NOW)
    db.close()
    c = client.get("/api/trading/overview", headers=ann).json()["controls"]
    assert c["emergency_stop"] is True and c["new_trades_enabled"] is False
