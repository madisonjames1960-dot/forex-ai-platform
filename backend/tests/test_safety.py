"""Safety fixes from the Dec 18 audit: loss room before a trade, execution-layer guard, emergency stop that
closes trades, close-all that goes on past a failure, loss-limit liquidation, per-user paper order ids."""
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.tenant import as_user, bind
from app.db.models import Decision, Position, SystemState
from app.execution.broker import PaperBroker
from app.execution.oanda_broker import BrokerRejected
from app.market_data import service as market
from app.risk.engine import evaluate
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests import conftest
from tests.conftest import make_user
from tests.test_risk import ACCT, BUY, CTL, LIM, MKT, Q, failed
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run, start_paper  # noqa: F401
from tests.conftest import automatic


# ---------- risk engine: loss room ----------

def test_open_trades_risk_counts_against_daily_room():
    # limit $100 today; already -60 and open trades could lose 0 more -> room 40 < this trade's $50
    r = evaluate(BUY, Q, replace(ACCT, day_pnl=-60), LIM, CTL, MKT)
    assert not r.approved and "Daily loss room" in failed(r)
    # no loss yet, but open trades could still lose $70 at their stops -> room 30
    r = evaluate(BUY, Q, replace(ACCT, open_risk_usd=70), LIM, CTL, MKT)
    assert not r.approved and "Daily loss room" in failed(r)
    # room is enough
    assert evaluate(BUY, Q, replace(ACCT, open_risk_usd=40), LIM, CTL, MKT).approved


def test_weekly_room_counts_open_risk_too():
    r = evaluate(BUY, Q, replace(ACCT, week_pnl=-200, day_pnl=0, open_risk_usd=60), LIM, CTL, MKT)
    assert not r.approved and "Weekly loss room" in failed(r)


def test_account_state_reports_open_risk_from_current_price(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    p = db.scalars(select(Position)).one()
    q = {"EUR_USD": {"bid": 1.10000, "ask": 1.10010, "mid": 1.10005}}
    acct, info = st.account_state(db, q, NOW)
    expected = (1.10000 - float(p.stop)) * p.units  # from the exit price down to the stop
    assert acct.open_risk_usd == pytest.approx(expected, abs=0.05) and info["open_risk_usd"] == pytest.approx(expected, abs=0.05)
    acct, _ = st.account_state(db, {}, NOW)  # no price: count the full planned risk, to be safe
    assert acct.open_risk_usd == pytest.approx(float(p.risk_usd), abs=0.01)


# ---------- execution-layer guard ----------

def test_broker_refuses_order_when_emergency_stop_is_on(client, auth, db, fake):
    s = st.system_state(db)
    s.emergency_stop = True
    db.commit()
    q = {"bid": 1.1, "ask": 1.1001}
    with pytest.raises(BrokerRejected, match="Emergency stop"):
        PaperBroker(db).open(client_order_id="x1", instrument="EUR_USD", direction=1, units=1000, stop=1.09,
                             target=1.12, quote=q, meta={"strategy": "t", "version": "1"}, now=NOW)
    assert db.scalar(select(func.count()).select_from(Position)) == 0


def test_broker_refuses_order_that_does_not_fit_the_loss_room(client, auth, db, fake):
    # paper account 10,000, daily limit 1% = $100; this order risks ~$200
    q = {"bid": 1.1, "ask": 1.1001}
    with pytest.raises(BrokerRejected, match="loss room"):
        PaperBroker(db).open(client_order_id="x2", instrument="EUR_USD", direction=1, units=20000, stop=1.09,
                             target=1.12, quote=q, meta={"strategy": "t", "version": "1"}, now=NOW)
    # a small order fits
    PaperBroker(db).open(client_order_id="x3", instrument="EUR_USD", direction=1, units=2000, stop=1.09,
                         target=1.12, quote=q, meta={"strategy": "t", "version": "1"}, now=NOW)
    assert db.scalar(select(func.count()).select_from(Position)) == 1


# ---------- emergency stop closes trades ----------

def test_emergency_stop_closes_open_trades_and_blocks_new_ones(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    assert db.scalar(select(func.count()).select_from(Position).where(Position.status == "open")) == 1
    body = client.post("/api/system/emergency-stop", headers=auth, json={"on": True}).json()
    assert body["emergency_stop"] is True and len(body["closed"]) == 1 and body["failed"] == []
    db.expire_all()
    p = db.scalars(select(Position)).one()
    assert p.status == "closed" and p.exit_reason == "emergency stop"
    fake.last_h1 = fake.last_h1 + timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=1))
    assert db.scalar(select(func.count()).select_from(Position)) == 1  # nothing new opened
    d = db.scalars(select(Decision).order_by(Decision.id.desc())).first()
    assert d.outcome == "rejected" and "Emergency stop" in d.reason


def test_emergency_stop_retries_a_trade_it_could_not_close(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)

    def no_prices(_):
        from app.market_data.base import ProviderError
        raise ProviderError("prices down")
    orig = fake.get_quotes
    fake.get_quotes = no_prices
    market.clear_quote_cache()
    body = client.post("/api/system/emergency-stop", headers=auth, json={"on": True}).json()
    assert body["closed"] == [] and len(body["failed"]) == 1 and "No live price" in body["failed"][0]["error"]
    fake.get_quotes = orig  # prices are back: the next cycle closes it
    market.clear_quote_cache()
    run_cycle(db, NOW + timedelta(minutes=5))
    db.expire_all()
    assert db.scalars(select(Position)).one().status == "closed"


def test_close_all_goes_on_past_a_failure(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    # a second open trade on a pair with no price
    now = NOW
    db.add(Position(client_order_id="manual-x", strategy="x", version="1", instrument="NZD_USD", direction=1, units=1000,
                    entry_price=0.6, stop=0.59, target=0.62, risk_usd=10, entry_spread=0.0001, reason="t",
                    opened_at=now, checked_until=now, status="open", simulated=True, broker="paper"))
    db.commit()
    orig = fake.get_quotes
    fake.get_quotes = lambda ins: [q for q in orig(ins) if q.instrument == "EUR_USD"]
    market.clear_quote_cache()
    body = client.post("/api/trading/positions/close-all", headers=auth, json={"confirm_text": "CLOSE ALL"}).json()
    assert len(body["closed"]) == 1 and body["closed"][0]["instrument"] == "EUR_USD"
    assert len(body["failed"]) == 1 and body["failed"][0]["instrument"] == "NZD_USD"


# ---------- loss limit passed -> close everything ----------

def test_loss_limit_passed_closes_all_and_turns_new_trades_off(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    # a big realised loss today, booked after the trade opened (e.g. a price jump on another trade)
    db.add(Position(client_order_id="loss-x", strategy="x", version="1", instrument="GBP_USD", direction=1, units=1000,
                    entry_price=1.3, stop=1.29, target=1.32, risk_usd=10, entry_spread=0.0001, reason="t",
                    opened_at=NOW, checked_until=NOW, status="closed", closed_at=NOW, exit_price=1.2, exit_reason="stop (gap)",
                    pnl_usd=-150, r=-15, simulated=True, broker="paper"))
    db.commit()
    out = run_cycle(db, NOW + timedelta(minutes=5))
    assert any("Daily loss limit passed" in n for n in out["notes"])
    db.expire_all()
    eur = db.scalar(select(Position).where(Position.instrument == "EUR_USD"))
    assert eur.status == "closed" and eur.exit_reason == "loss limit"
    assert st.system_state(db).new_trades_enabled is False


# ---------- two users, same strategy, same pair, same bar (audit H1) ----------

def test_two_users_can_paper_trade_the_same_strategy_and_pair(client, auth, fake):
    from tests.test_multi_user import login
    conftest.TEST_USER["id"] = None
    bob = make_user("bob@example.com", role="user", name="Bob")
    owner = client.get("/api/auth/me", headers=auth).json()["id"]
    heads = {owner: auth, bob: login(client, "bob@example.com")}
    from app.db.session import get_db
    for uid, h in heads.items():
        db = next(get_db())
        bind(db, uid)
        promising_run(db)
        db.close()
        assert client.post("/api/trading/deployments", headers=h, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
        allow_unknown_calendar(client, h)
        assert client.post("/api/system/mode", headers=h, json={"mode": "paper"}).json()["new_trades_enabled"] is True
        automatic(client, h)  # the owner's own switch: trades go out without a tap
    for uid in heads:
        db = next(get_db())
        bind(db, uid)
        run_cycle(db, NOW)
        n = db.scalar(select(func.count()).select_from(Position))
        coid = db.scalar(select(Position.client_order_id))
        db.close()
        assert n == 1 and coid.startswith(f"paper:{uid}:")


# ---------- the AI can't get around any of this ----------

def test_assistant_stop_closes_trades_and_has_no_way_to_trade(client, auth, db, fake):
    from app.ai import assistant
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    reply, actions = assistant.command(db, "/stop", "owner@example.com")
    assert "closed" in reply and "Emergency stop ON" in actions
    db.expire_all()
    assert db.scalars(select(Position)).one().status == "closed"
    names = {t["name"] for t in assistant.TOOLS}
    for bad in ("place_order", "open_trade", "close_trade", "release_emergency_stop", "set_mode", "update_risk_settings",
                "enable_live"):
        assert bad not in names
