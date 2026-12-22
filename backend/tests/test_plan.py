"""Phase D: trade plans with honest confidence, NO TRADE for real money without a proven edge, the execution lock
and trade memory."""
import threading

import pytest
from sqlalchemy import select

from app.core.tenant import as_user
from app.db.models import Decision, Position, StrategyDeployment
from app.db.session import get_db
from app.execution.lock import ExecutionBusy, execution_lock
from app.trading import plan
from app.trading.cycle import run_cycle
from tests import conftest
from tests.test_brokers import ANN_ACCOUNT, ANN_TOKEN, PW, connect, oanda_accounts, user  # noqa: F401
from tests.test_live import LIVE_ACCOUNT, _live_account, live_switch, starter_limits  # noqa: F401
from tests.test_trading import NOW, PROVEN_SUMMARY, allow_unknown_calendar, db, fake, promising_run, start_paper  # noqa: F401
from tests.conftest import automatic

THIN = {"out_of_sample": {"trades": 31, "win_rate": 48.0, "expectancy_r": 0.12, "profit_factor": 1.25,
                          "avg_win_r": 1.6, "avg_loss_r": -1.0}}


def test_wilson_and_confidence_levels():
    lo, hi = plan.wilson(52, 100)
    assert 0.43 < lo < 0.52 < hi < 0.61
    proven = plan.confidence({"trades": 140, "win_rate": 52.1, "expectancy_r": 0.21, "avg_win_r": 1.4, "avg_loss_r": -1.0})
    assert proven["level"] == "medium" and proven["expectancy_low"] > 0 and proven["win_low"] < 0.521 < proven["win_high"]
    thin = plan.confidence(THIN["out_of_sample"])
    assert thin["level"] == "low" and thin["expectancy_low"] < 0 < thin["expectancy_r"]  # same edge, too few trades
    big = plan.confidence({"trades": 600, "win_rate": 55, "expectancy_r": 0.35, "avg_win_r": 1.5, "avg_loss_r": -1.0})
    assert big["level"] == "high"
    assert plan.confidence(None) is None and plan.confidence({"trades": 0}) is None
    assert "unseen" in proven["source"] and "cautious estimate" in proven["text"]


def test_verdicts():
    proven = plan.confidence({"trades": 140, "win_rate": 52.1, "expectancy_r": 0.21, "avg_win_r": 1.4, "avg_loss_r": -1.0})
    thin = plan.confidence(THIN["out_of_sample"])
    assert plan.verdict(proven, real_money=True)[0] == "TRADE"
    assert plan.verdict(thin, real_money=False)[0] == "PRACTICE ONLY"
    v, why = plan.verdict(thin, real_money=True)
    assert v == "NO TRADE" and why.startswith(plan.NO_TRADE_TEXT)
    assert plan.verdict(None, real_money=False)[0] == "NO TRADE"


def test_plan_fields_buy_and_sell():
    b = plan.build(instrument="EUR_USD", direction=1, entry=1.1000, stop=1.0980, target=1.1040, units=10000, risk_usd=20,
                   strategy="trend_following", tested={"trades": 140, "win_rate": 52.1, "expectancy_r": 0.21,
                                                       "avg_win_r": 1.4, "avg_loss_r": -1.0},
                   explain={"supports": ["Trend up on H4"], "could_fail": ["Trends end"]},
                   event_risk={"known": True, "blocking": []})
    assert b["side"] == "Buy" and b["entry_zone"] == [1.1, 1.1005] and b["stop_pips"] == 20.0 and b["reward_to_risk"] == 2.0
    assert b["lots"] == 0.1 and b["verdict"] == "TRADE" and b["evidence_for"] and b["evidence_against"]
    assert "1.098" in b["invalidation"]
    s = plan.build(instrument="USD_JPY", direction=-1, entry=150.00, stop=150.40, target=149.20, units=5000, risk_usd=13,
                   strategy="breakout", event_risk={"known": False, "blocking": []})
    assert s["side"] == "Sell" and s["entry_zone"] == [149.9, 150.0] and s["verdict"] == "NO TRADE"
    assert "unknown" in s["event_risk"]


def test_paper_trade_carries_plan_and_memory(client, auth, db, fake):
    start_paper(client, auth, db, summary=THIN)
    run_cycle(db, NOW)
    d = db.scalars(select(Decision).order_by(Decision.id.desc())).first()
    assert d.outcome == "approved"  # practice still trades: that is how a demo record is built
    p = d.proposal["plan"]
    assert p["verdict"] == "PRACTICE ONLY" and p["confidence"]["level"] == "low" and p["entry_zone"][0] <= p["entry"] <= p["entry_zone"][1]
    pos = db.get(Position, d.position_id)
    m = pos.memory
    assert m["how"] == "cycle" and m["plan_verdict"] == "PRACTICE ONLY" and m["fill"] == float(pos.entry_price)
    assert m["slippage_pips"] is not None and m["spread_pips"] is not None and "sessions" in m
    j = client.get("/api/trading/positions?status=open", headers=auth).json()
    item = next(x for x in j["items"] if x["id"] == pos.id)
    assert item["memory"]["plan_verdict"] == "PRACTICE ONLY"


def test_real_money_needs_a_proven_edge(client, auth, fake, oanda_accounts, live_switch, monkeypatch):  # noqa: F811
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    me = client.get("/api/auth/me", headers=ann).json()["id"]
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "real money"}).status_code == 200
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    s = next(get_db())
    with as_user(s, me):
        promising_run(s, summary=THIN)  # passed the Lab, but only 31 unseen trades: edge not statistically proven
    s.close()
    assert client.post("/api/trading/deployments", headers=ann, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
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
        assert d.outcome == "no_edge" and d.reason.startswith(plan.NO_TRADE_TEXT) and d.proposal["plan"]["verdict"] == "NO TRADE"
    s.close()
    assert len(oanda_accounts["ann"].open()) == 0  # nothing reached the broker


def test_execution_lock_blocks_a_second_sender(db):
    got_in = threading.Event()
    release = threading.Event()

    def first():
        s = next(get_db())
        with execution_lock(s, 7, "oanda_live", 3):
            got_in.set()
            release.wait(5)
        s.close()

    t = threading.Thread(target=first)
    t.start()
    assert got_in.wait(5)
    with pytest.raises(ExecutionBusy):
        with execution_lock(db, 7, "oanda_live", 3, wait=0.5):
            pass
    with execution_lock(db, 7, "oanda_live", 4, wait=0.5):  # another account is not blocked
        pass
    release.set()
    t.join(5)
    with execution_lock(db, 7, "oanda_live", 3, wait=1.0):  # free again after the first sender finished
        pass


def test_find_now_says_no_trade_with_reasons(client, auth, db, fake):
    start_paper(client, auth, db, summary=THIN)
    for dep in db.scalars(select(StrategyDeployment)).all():
        dep.enabled = False
    db.commit()
    r = client.post("/api/trade-ideas/find", headers=auth).json()
    assert r["verdict"] == "NO TRADE" and r["no_trade_text"].startswith(plan.NO_TRADE_TEXT)
    assert plan.no_trade_summary([{"pair": "EUR/USD", "strategy": "breakout", "result": "No setup this hour."}]).startswith(plan.NO_TRADE_TEXT)
