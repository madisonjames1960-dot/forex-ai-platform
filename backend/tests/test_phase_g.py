"""Phase G: trade management, losing-streak pause, weekend guard, demo record before real money."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx

from app.db.models import Position
from app.execution.broker import PaperBroker
from app.execution.oanda_broker import OandaBroker
from app.risk.engine import Controls, MarketState, evaluate
from app.trading import state as st
from app.trading.cycle import manage_trades
from app.trading.manage import Manage, plan
from tests.test_risk import ACCT, BUY, CTL, LIM, MKT, Q, failed
from tests.test_trading import NOW, db  # noqa: F401


# ---------------- pure management rules ----------------

def test_break_even_moves_stop_only_after_target_r_and_only_tighter():
    cfg = Manage(be_at_r=1.0)
    # buy at 1.1000, stop 1.0980 (20 pips = 1R). Best so far +0.8R: nothing.
    assert plan(1, 1.1, 1.098, 1.098, 1.1016, 1.1016, None, cfg, False).new_stop is None
    a = plan(1, 1.1, 1.098, 1.098, 1.1018, 1.1022, None, cfg, False)  # best +1.1R
    assert a.new_stop is not None and 1.1 < a.new_stop < 1.1002 and "break-even" in a.notes[0]
    # already at break-even: no change; never moves back down
    assert plan(1, 1.1, 1.098, a.new_stop, 1.1018, 1.1022, None, cfg, False).new_stop is None
    # a sell mirrors it
    s = plan(-1, 1.1, 1.102, 1.102, 1.0975, 1.0975, None, cfg, False)
    assert s.new_stop is not None and 1.0998 < s.new_stop < 1.1


def test_trailing_stop_follows_best_price_and_never_crosses_price():
    cfg = Manage(be_at_r=1.0, trail_atr=1.0)
    # best +2R (1.1040), ATR 10 pips -> trail at 1.1030; price now 1.1035
    a = plan(1, 1.1, 1.098, 1.098, 1.1035, 1.1040, 0.0010, cfg, False)
    assert abs(a.new_stop - 1.1030) < 1e-9
    # price has fallen to 1.1029: trailing level 1.1030 would be above price -> falls back to break-even
    b = plan(1, 1.1, 1.098, 1.098, 1.1029, 1.1040, 0.0010, cfg, False)
    assert b.new_stop < 1.1029
    # trailing does not start before the trade is safe (best +0.5R)
    assert plan(1, 1.1, 1.098, 1.098, 1.101, 1.101, 0.0002, cfg, False).new_stop is None


def test_partial_once_at_target_r():
    cfg = Manage(partial_at_r=1.5, partial_pct=40)
    assert plan(1, 1.1, 1.098, 1.098, 1.1031, 1.1031, None, cfg, False).partial_fraction == 0.4
    assert plan(1, 1.1, 1.098, 1.098, 1.1031, 1.1031, None, cfg, True).partial_fraction is None  # already taken
    assert plan(1, 1.1, 1.098, 1.098, 1.1020, 1.1040, None, cfg, False).partial_fraction is None  # now only +1R
    assert plan(1, 1.1, 1.098, 1.098, 1.1031, 1.1031, None, Manage(), False).new_stop is None    # all off


# ---------------- risk-engine rules ----------------

def test_weekend_cutoff_blocks_new_trades():
    r = evaluate(BUY, Q, ACCT, LIM, CTL, replace(MKT, hours_to_weekend=2.0))
    assert "Weekend" in failed(r)
    assert evaluate(BUY, Q, ACCT, LIM, CTL, replace(MKT, hours_to_weekend=30.0)).approved
    assert evaluate(BUY, Q, ACCT, replace(LIM, weekend_cutoff_hours=0), CTL, replace(MKT, hours_to_weekend=2.0)).approved


def test_streak_pauses_and_demo_record_checks():
    r = evaluate(BUY, Q, replace(ACCT, streak_pause="The account lost 4 trades in a row"), LIM, CTL, MKT)
    assert "Losing streak" in failed(r)
    r = evaluate(BUY, Q, replace(ACCT, strategy_pauses=(("test", "Strategy test lost 4"),)), LIM, CTL, MKT)
    assert "Strategy losing streak" in failed(r)
    assert evaluate(BUY, Q, replace(ACCT, strategy_pauses=(("other", "x"),)), LIM, CTL, MKT).approved
    real = Controls("paper", True, False, real_money=True, demo_ok=False, demo_note="3 demo trades; 20 needed")
    assert "Demo record" in failed(evaluate(BUY, Q, ACCT, LIM, real, MKT))
    assert evaluate(BUY, Q, ACCT, LIM, replace(real, demo_ok=True), MKT).approved


def test_hours_to_weekend():
    assert abs(st.hours_to_weekend(datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc)) - 2.0) < 1e-6  # Fri 15:00 NY
    assert st.hours_to_weekend(NOW) > 48  # Wednesday afternoon


# ---------------- with the database ----------------

def _pos(i, pnl, strategy="always", broker="paper", closed=True, when=NOW, instrument="EUR_USD"):
    return Position(client_order_id=f"g-{strategy}-{broker}-{i}", strategy=strategy, version="1.0", instrument=instrument,
                    direction=1, units=10000, entry_price=1.1, stop=1.098, target=1.104, risk_usd=20, entry_spread=0.0001,
                    reason="t", opened_at=when - timedelta(hours=2), checked_until=when,
                    status="closed" if closed else "open", closed_at=when - timedelta(minutes=i) if closed else None,
                    exit_price=1.1, exit_reason="stop", pnl_usd=pnl if closed else None,
                    r=(pnl / 20) if closed else None, simulated=broker == "paper", broker=broker)


def test_losing_streak_pause_from_history(db):  # noqa: F811
    rs = st.risk_settings(db)
    for i, pnl in enumerate([-20, -20, -20, -20, 40]):   # newest first: 4 losses, then a win
        db.add(_pos(i, pnl))
    db.add(_pos(9, -20, strategy="other"))
    db.commit()
    acct, per = st.streak_pauses(db, "paper", rs, NOW)
    assert acct and "The account lost 4" in acct    # 4 newest trades are losses
    per = dict(per)
    assert set(per) == {"always"} and "4 trades in a row" in per["always"]  # "other" has only 1 loss
    assert st.streak_pauses(db, "paper", rs, NOW + timedelta(hours=25))[1] == ()  # pause over after 24 h
    rs.max_losing_streak = 5
    db.commit()
    assert st.streak_pauses(db, "paper", rs, NOW)[1] == ()


def test_account_streak(db):  # noqa: F811
    for i in range(4):
        db.add(_pos(i, -20, strategy=f"s{i}"))
    db.commit()
    acct, per = st.streak_pauses(db, "paper", st.risk_settings(db), NOW)
    assert acct and "The account lost 4" in acct and per == ()


def test_demo_record_rules(db):  # noqa: F811
    ok, why = st.demo_record(db, "always", "EUR_USD", 20, 0.3)
    assert not ok and "0 demo trades" in why
    for i in range(20):
        db.add(_pos(i, 4 if i % 2 else -2, broker="paper" if i < 10 else "oanda_practice"))  # avg +0.05R
    db.add(_pos(99, 400, broker="oanda_live"))  # real-money trades never count as demo
    db.commit()
    ok, why = st.demo_record(db, "always", "EUR_USD", 20, 0.3)
    assert not ok and "less than half" in why
    ok, why = st.demo_record(db, "always", "EUR_USD", 20, 0.08)
    assert ok and "20 trades" in why


def test_paper_management_moves_stop_takes_partial_and_keeps_one_trade(db):  # noqa: F811
    rs = st.risk_settings(db)
    rs.be_at_r, rs.partial_at_r, rs.partial_pct = 1.0, 1.5, 50
    db.add(_pos(0, None, closed=False))
    db.commit()
    acct = st.paper_account(db)
    bal0 = float(acct.balance)
    pos = db.query(Position).one()
    broker = PaperBroker(db, 0.0)
    quotes = {"EUR_USD": {"bid": 1.1032, "ask": 1.1033, "mid": 1.10325, "stale": False, "tradeable": True}}  # +1.6R
    notes = manage_trades(db, broker, quotes, NOW, "paper")
    db.refresh(pos)
    assert float(pos.initial_stop) == 1.098 and pos.initial_units == 10000
    assert pos.units == 5000 and pos.partial_taken and float(pos.partial_pnl_usd) == 16.0
    assert 1.1 < float(pos.stop) < 1.1002 and "break-even" in pos.manage_note
    assert any("took 5000 units" in n for n in notes)
    assert abs(float(st.paper_account(db).balance) - (bal0 + 16.0)) < 0.01
    manage_trades(db, broker, quotes, NOW, "paper")  # second pass: no second partial, stop unchanged
    db.refresh(pos)
    assert pos.units == 5000
    broker.close(pos, 1.104, "target", NOW)
    assert float(pos.pnl_usd) == 36.0 and float(pos.r) == 1.8  # 16 (half at +1.6R) + 20 (half at +2R), risk $20


def test_weekend_close_option(db):  # noqa: F811
    rs = st.risk_settings(db)
    rs.close_before_weekend = True
    db.add(_pos(0, None, closed=False))
    db.commit()
    fri = datetime(2026, 12, 18, 21, 45, tzinfo=timezone.utc)  # 16:45 New York, 15 min before the close
    quotes = {"EUR_USD": {"bid": 1.1005, "ask": 1.1006, "mid": 1.10055, "stale": False, "tradeable": True}}
    manage_trades(db, PaperBroker(db, 0.0), quotes, fri, "paper")
    pos = db.query(Position).one()
    assert pos.status == "closed" and pos.exit_reason == "weekend"


def test_oanda_move_stop_and_partial(db):  # noqa: F811
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content) if req.content else {}
        calls.append((req.method, req.url.path.split("/v3/accounts/001", 1)[1], body))
        if req.url.path.endswith("/orders"):
            return httpx.Response(200, json={"stopLossOrderTransaction": {"price": body["stopLoss"]["price"]}})
        if req.url.path.endswith("/close"):
            return httpx.Response(200, json={"orderFillTransaction": {
                "tradeReduced": {"units": "-4000", "realizedPL": "12.50", "financing": "-0.20"}, "halfSpreadCost": "0.30"}})
        return httpx.Response(404, json={})
    b = OandaBroker(db, "tok", "001", transport=httpx.MockTransport(handler))
    pos = _pos(0, None, broker="oanda_practice", closed=False)
    pos.broker_trade_id = "77"
    db.add(pos)
    db.commit()
    b.move_stop(pos, 1.10012)
    assert calls[0][:2] == ("PUT", "/trades/77/orders") and calls[0][2]["stopLoss"]["price"] == "1.10012"
    assert float(pos.stop) == 1.10012
    got = b.close_part(pos, 4000, 1.103, NOW)
    assert calls[1][2] == {"units": "4000"} and round(got, 2) == 12.30
    assert pos.units == 6000 and float(pos.partial_pnl_usd) == 12.30
