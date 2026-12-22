"""Signals only: the bot sends nothing to a broker. Each approved trade becomes a signal the user places by hand,
sized for the balance they typed in whole 0.01 lots, followed at live prices so results and loss limits stay true.
The paper account is never touched. Gold and silver can be priced from a connected Capital.com account."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models import Decision, NotificationLog, Position
from app.notify import service as notify
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_capital_broker import cap, connect  # noqa: F401
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic


def start_signals(client, auth, db, balance=1000):
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    r = client.post("/api/system/broker", headers=auth, json={"broker": "signals"})
    assert r.status_code == 422 and "balance" in r.json()["detail"]  # a balance first, so sizes fit the account
    assert client.put("/api/signals/balance", headers=auth, json={"balance": balance}).json() == {"balance": balance}
    assert client.post("/api/system/broker", headers=auth, json={"broker": "signals"}).status_code == 200
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 200


def test_cycle_sends_a_signal_sized_for_the_typed_balance(client, auth, db, fake):
    paper_before = float(st.paper_account(db).balance)
    start_signals(client, auth, db)
    t0 = datetime.now(timezone.utc) - timedelta(minutes=1)
    run_cycle(db, NOW)
    pos = db.scalar(select(Position).where(Position.broker == "signals"))
    assert pos is not None and pos.simulated
    assert pos.units % 1000 == 0 and pos.units >= 1000  # whole 0.01 lots of EUR/USD
    assert float(pos.risk_usd) <= 1000 * 0.02  # sized for the 1,000 USD typed in, not the paper account
    d = db.scalar(select(Decision).where(Decision.position_id == pos.id))
    assert "Signal sent" in d.reason
    assert float(st.paper_account(db).balance) == paper_before

    out = client.get("/api/signals", headers=auth).json()
    assert out["on"] is True and out["balance"] == 1000
    s = out["items"][0]
    assert s["side"] == "Buy" and s["pair"] == "EUR/USD" and s["lots"] == pos.units / 100000
    assert s["state"] in ("fresh", "moved", "running") and s["dont_enter_beyond"] > s["entry_price"]
    assert client.post(f"/api/signals/{pos.id}/action", headers=auth, json={"action": "took"}).json()["action"] == "took"
    assert client.get("/api/signals", headers=auth).json()["items"][0]["action"] == "took"

    notify.after_cycle(db, t0)
    log = db.scalar(select(NotificationLog).where(NotificationLog.key == f"open:{pos.id}"))
    assert log.title == "Signal: Buy EUR/USD" and "lots" in log.body and "stop loss" in log.body


def test_closing_a_signal_by_hand_leaves_the_paper_account_alone(client, auth, db, fake):
    start_signals(client, auth, db)
    run_cycle(db, NOW)
    pos = db.scalar(select(Position).where(Position.broker == "signals"))
    paper_before = float(st.paper_account(db).balance)
    r = client.post(f"/api/trading/positions/{pos.id}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200, r.text
    db.refresh(pos)
    assert pos.status == "closed" and float(st.paper_account(db).balance) == paper_before
    t0 = datetime.now(timezone.utc) - timedelta(minutes=1)
    notify.after_cycle(db, t0)
    log = db.scalar(select(NotificationLog).where(NotificationLog.key == f"close:{pos.id}"))
    assert "signal ended" in log.title and "close it at your broker" in log.body


def test_a_stop_move_tells_the_user_to_move_theirs(client, auth, db, fake):
    start_signals(client, auth, db)
    run_cycle(db, NOW)
    pos = db.scalar(select(Position).where(Position.broker == "signals"))
    pos.initial_stop, pos.stop = pos.stop, pos.entry_price  # first look, then break-even
    db.commit()
    notify.after_cycle(db, datetime.now(timezone.utc))
    log = db.scalar(select(NotificationLog).where(NotificationLog.key.like(f"sigstop:{pos.id}:%")))
    assert log.title.startswith("Move your EUR/USD stop to") and client.get("/api/signals", headers=auth).json()["items"][0]["stop_moved"]


def test_signal_actions_only_for_signals(client, auth, db, fake):
    assert client.post("/api/signals/999/action", headers=auth, json={"action": "took"}).status_code == 404
    assert client.put("/api/signals/balance", headers=auth, json={"balance": 0}).status_code == 422


def test_gold_signals_get_prices_from_a_connected_capital_account(client, auth, db, fake, cap):
    """No MetaTrader needed: a free Capital.com demo account supplies gold prices that the data account lacks.
    Nothing is ever sent to it in Signals mode."""
    assert connect(client, auth).status_code == 201
    assert client.put("/api/signals/balance", headers=auth, json={"balance": 2000}).status_code == 200
    assert client.post("/api/system/broker", headers=auth, json={"broker": "signals"}).status_code == 200
    from app.market_data import service
    service.clear_quote_cache()
    client.put("/api/market/catalogue", headers=auth, json={"enabled": ["EUR_USD", "XAU_USD"]})
    prices = {p["instrument"]: p for p in client.get("/api/market/prices", headers=auth).json()["prices"]}
    assert prices["XAU_USD"]["source"] == "Capital.com" and prices["XAU_USD"]["bid"] == 2650.1
    assert not cap.positions  # prices only: no orders at Capital.com
    from app.market_data.specs import spec_for
    sp = spec_for(db, "XAU_USD")
    assert sp.min_units == 1 and sp.unit_step == 1  # 0.01 lot of gold = 1 ounce
