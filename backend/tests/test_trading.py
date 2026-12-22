"""Paper trading end to end: deploy rules, cycle, risk rejections, stops/targets, restart safety, controls."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.db.models import BacktestRun, Decision, PaperAccount, Position
from app.db.session import get_db
from app.market_data import service as market
from app.market_data.base import Bar, MarketDataAdapter, Quote as MQuote
from app.strategies.base import Signal, Strategy
from app.strategies.library import STRATEGIES
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.conftest import automatic

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)  # Wednesday: London + New York open
LAST_H1 = NOW.replace(minute=0) - timedelta(hours=1)


class FakeMarket(MarketDataAdapter):
    name = "oanda"

    def __init__(self):
        self.bid, self.ask = 1.10000, 1.10010
        self.m5: list[Bar] = []
        self.last_h1 = LAST_H1

    def get_quotes(self, instruments):
        t = datetime.now(timezone.utc)
        return [MQuote(i, t, self.bid, self.ask, True) for i in instruments]

    def get_candles(self, instrument, granularity, count):
        if granularity == "M5":
            return self.m5
        out = []
        for k in range(count):
            t = self.last_h1 - timedelta(hours=count - 1 - k)
            out.append(Bar(t, 1.1, 1.1008, 1.0992, 1.1, 10, True))
        return out

    def test_connection(self):
        return {"ok": True}


class AlwaysBuy(Strategy):
    def prepare(self, df, p):
        return {"c": df["close"].to_numpy()}

    def signal(self, i, a, p):
        c = a["c"][i]
        return Signal(1, c - 0.0020, c + 0.0040, "test signal")


@pytest.fixture
def fake(monkeypatch):
    f = FakeMarket()
    market.set_adapter(f)
    monkeypatch.setitem(STRATEGIES, "always", AlwaysBuy("always", "Always buy", "1.0", "test", {}, warmup=10))
    return f


@pytest.fixture
def db():
    gen = get_db()
    s = next(gen)
    yield s
    s.close()


def promising_run(db, strategy="always", inst="EUR_USD", verdict="promising", version="1.0", summary=None):
    r = BacktestRun(job_id=1, strategy=strategy, version=version, instrument=inst, timeframe="H1",
                    period_start=NOW - timedelta(days=900), period_end=NOW, params={}, costs={}, verdict=verdict,
                    summary=summary or {})
    db.add(r)
    db.commit()
    return r


def allow_unknown_calendar(client, auth):
    s = client.get("/api/risk/settings", headers=auth).json()["settings"]
    s = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")} | {"block_when_calendar_unknown": False}
    r = client.put("/api/risk/settings", headers=auth, json=s)
    assert r.status_code == 200 and "block_when_calendar_unknown" in r.json()["loosened"]


def start_paper(client, auth, db, summary=None):
    promising_run(db, summary=summary)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    assert client.post("/api/system/mode", headers=auth, json={"mode": "paper"}).json()["new_trades_enabled"] is True
    automatic(client, auth)  # the owner's own switch: trades go out without a tap


def test_deploy_requires_promising_verdict(client, auth, db, fake):
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"})
    assert r.status_code == 409
    promising_run(db, verdict="weak")
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 409
    promising_run(db, version="0.9")  # tested an older version of the strategy
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 409
    items = client.get("/api/trading/eligible", headers=auth).json()["items"]
    assert items[0]["eligible"] is False and "re-run" in items[0]["why_not"]


def test_analysis_mode_places_nothing(client, auth, db, fake):
    promising_run(db)
    client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"})
    run_cycle(db, NOW)
    assert db.scalar(select(func.count()).select_from(Decision)) == 0
    assert db.scalar(select(func.count()).select_from(Position)) == 0


def test_cycle_opens_once_per_bar_and_survives_restart(client, auth, db, fake):
    start_paper(client, auth, db)
    out = run_cycle(db, NOW)
    pos = db.scalars(select(Position)).all()
    assert len(pos) == 1 and pos[0].simulated and pos[0].direction == 1
    assert float(pos[0].entry_price) == pytest.approx(1.10010 + 0.00005)  # ask + 0.5 pip slippage
    assert out["account"]["open_positions"] == 1
    d = db.scalars(select(Decision)).all()
    assert len(d) == 1 and d[0].outcome == "approved" and d[0].position_id == pos[0].id
    run_cycle(db, NOW + timedelta(minutes=1))  # same bar again: nothing new
    db.close()
    gen = get_db()  # "restart": brand new session
    db2 = next(gen)
    run_cycle(db2, NOW + timedelta(minutes=2))
    assert db2.scalar(select(func.count()).select_from(Position)) == 1
    assert db2.scalar(select(func.count()).select_from(Decision)) == 1
    db2.close()


def test_one_position_per_pair_is_enforced_on_next_bar(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    fake.last_h1 = LAST_H1 + timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=1))
    rej = db.scalars(select(Decision).where(Decision.outcome == "rejected")).all()
    assert len(rej) == 1 and any(c["name"] == "One per pair" and not c["passed"] for c in rej[0].checks)


def test_emergency_stop_rejects_and_is_journaled(client, auth, db, fake):
    start_paper(client, auth, db)
    client.post("/api/system/emergency-stop", headers=auth, json={"on": True})
    run_cycle(db, NOW)
    d = db.scalars(select(Decision)).one()
    assert d.outcome == "rejected" and "Emergency stop" in d.reason
    assert db.scalar(select(func.count()).select_from(Position)) == 0
    # releasing the stop does NOT turn new trades back on by itself
    s = client.post("/api/system/emergency-stop", headers=auth, json={"on": False}).json()
    assert s["new_trades_enabled"] is False
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).json()["new_trades_enabled"] is True


def test_stop_hit_on_m5_candle_closes_at_minus_one_r(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    p = db.scalars(select(Position)).one()
    fake.m5 = [Bar(NOW + timedelta(minutes=5), 1.1000, 1.1003, 1.0970, 1.0975, 10, True)]
    run_cycle(db, NOW + timedelta(minutes=11))
    db.refresh(p)
    assert p.status == "closed" and p.exit_reason == "stop"
    assert float(p.exit_price) == pytest.approx(float(p.stop) - 0.00005)
    assert float(p.r) == pytest.approx(-1.0, abs=0.05)
    acct = db.get(PaperAccount, 1)
    assert float(acct.balance) == pytest.approx(10000 + float(p.pnl_usd), abs=0.01)
    assert float(p.mae_pips) > 20


def test_m5_bar_before_entry_is_ignored_and_target_hit_on_live_price(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    p = db.scalars(select(Position)).one()
    fake.m5 = [Bar(NOW - timedelta(minutes=5), 1.1, 1.1001, 1.0900, 1.1, 10, True)]  # before entry: must not stop us out
    run_cycle(db, NOW + timedelta(minutes=6))
    db.refresh(p)
    assert p.status == "open"
    fake.bid, fake.ask = 1.10500, 1.10510
    market.clear_quote_cache()  # the app caches prices for 2 seconds
    run_cycle(db, NOW + timedelta(minutes=7))
    db.refresh(p)
    assert p.status == "closed" and p.exit_reason == "target" and float(p.r) > 1.5


def test_manual_close_requires_confirmation(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    pid = db.scalars(select(Position)).one().id
    assert client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={}).status_code == 400
    assert client.post("/api/trading/positions/close-all", headers=auth, json={"confirm_text": "yes"}).status_code == 400
    r = client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200 and r.json()["closed"][0]["exit_reason"] == "manual close"
    ov = client.get("/api/trading/overview", headers=auth).json()
    assert ov["account"]["open_positions"] == 0 and "SIMULATED" in ov["label"]
    an = client.get("/api/trading/analytics", headers=auth).json()
    assert an["metrics"]["trades"] == 1 and an["by_pair"]["EUR/USD"]["trades"] == 1


def test_mode_and_risk_settings_guards(client, auth, db, fake):
    assert client.post("/api/system/mode", headers=auth, json={"mode": "live"}).status_code == 403
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 409  # analysis mode
    s = client.get("/api/risk/settings", headers=auth).json()["settings"]
    base = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")}
    assert client.put("/api/risk/settings", headers=auth, json=base | {"risk_per_trade_pct": 5}).status_code == 422
    assert client.put("/api/risk/settings", headers=auth, json=base | {"max_daily_loss_pct": 4, "max_weekly_loss_pct": 3}).status_code == 422
    assert client.put("/api/risk/settings", headers=auth, json=base | {"allowed_sessions": ["Mars"]}).status_code == 422
    r = client.put("/api/risk/settings", headers=auth, json=base | {"risk_per_trade_pct": 0.25, "max_leverage": 20})
    assert r.json()["loosened"] == ["max_leverage"]  # tighter risk is not flagged, more leverage is
    audit = client.get("/api/system/audit", headers=auth).json()["items"]
    assert any(a["action"] == "risk.settings_changed" for a in audit)


def test_phase_b_risk_settings_and_strategy_switch(client, auth, db, fake):
    s = client.get("/api/risk/settings", headers=auth).json()["settings"]
    assert s["max_total_risk_pct"] == 2.0 and s["max_correlated_risk_pct"] == 1.0 and s["min_stop_atr"] == 0.5
    base = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")}
    # correlated cap below risk per trade would block every trade; total below correlated makes no sense
    assert client.put("/api/risk/settings", headers=auth, json=base | {"max_correlated_risk_pct": 0.2}).status_code == 422
    assert client.put("/api/risk/settings", headers=auth, json=base | {"max_total_risk_pct": 0.8}).status_code == 422
    r = client.put("/api/risk/settings", headers=auth, json=base | {"min_stop_atr": 0.2, "max_total_risk_pct": 1.5})
    assert r.status_code == 200 and r.json()["loosened"] == ["min_stop_atr"]
    # an older page that doesn't send the new fields keeps the saved values
    old = {k: v for k, v in base.items() if k not in ("max_total_risk_pct", "max_correlated_risk_pct",
                                                       "max_slippage_stop_pct", "min_stop_atr", "disabled_strategies")}
    assert client.put("/api/risk/settings", headers=auth, json=old).json()["settings"]["max_total_risk_pct"] == 1.5
    r = client.put("/api/risk/strategy-switch", headers=auth, json={"strategy": "trend_pullback", "enabled": False})
    assert r.json()["disabled_strategies"] == ["trend_pullback"]
    assert st.limits(st.risk_settings(db)).disabled_strategies == ("trend_pullback",)
    r = client.put("/api/risk/strategy-switch", headers=auth, json={"strategy": "trend_pullback", "enabled": True})
    assert r.json()["disabled_strategies"] == []


def test_phase_g_settings(client, auth, db, fake):
    s = client.get("/api/risk/settings", headers=auth).json()["settings"]
    assert s["max_losing_streak"] == 4 and s["min_demo_trades"] == 20 and s["be_at_r"] == 0 and s["close_before_weekend"] is False
    base = {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")}
    assert client.put("/api/risk/settings", headers=auth, json=base | {"min_demo_trades": 5}).status_code == 422
    r = client.put("/api/risk/settings", headers=auth, json=base | {"be_at_r": 1.0, "trail_atr": 2.0, "close_before_weekend": True,
                                                                    "min_demo_trades": 15, "max_losing_streak": 3})
    assert r.status_code == 200 and r.json()["loosened"] == ["min_demo_trades"]  # management on/off is not loosening
    out = r.json()["settings"]
    assert out["be_at_r"] == 1.0 and out["close_before_weekend"] is True and out["max_losing_streak"] == 3


def test_trading_day_boundaries():
    # 16:59 New York on Wed -> day started Tue 17:00 NY; 17:01 -> started Wed 17:00 NY (EST = UTC-5)
    assert st.day_start(datetime(2026, 12, 16, 21, 59, tzinfo=timezone.utc)) == datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc)
    assert st.day_start(datetime(2026, 12, 16, 22, 1, tzinfo=timezone.utc)) == datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)
    assert st.week_start(datetime(2026, 12, 16, 12, tzinfo=timezone.utc)) == datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc)


# In-sample numbers look better on purpose: the signal must show only the unseen-data (out-of-sample) results.
LAB_SUMMARY = {"split_time": "2025-06-01T00:00:00+00:00",
               "in_sample": {"trades": 300, "win_rate": 71.0, "expectancy_r": 0.9, "profit_factor": 3.1, "max_drawdown_pct": 4.0},
               "out_of_sample": {"trades": 140, "win_rate": 52.1, "expectancy_r": 0.21, "profit_factor": 1.4,
                                 "max_drawdown_pct": 9.5}}


# Enough unseen trades that the cautious estimate stays above zero: a proven edge, so real money may trade.
PROVEN_SUMMARY = {"split_time": "2025-06-01T00:00:00+00:00",
                  "out_of_sample": {"trades": 140, "win_rate": 52.1, "expectancy_r": 0.21, "profit_factor": 1.4,
                                    "avg_win_r": 1.4, "avg_loss_r": -1.0, "max_drawdown_pct": 9.5}}


def test_signal_carries_tested_odds_from_unseen_data(client, auth, db, fake):
    start_paper(client, auth, db, summary=LAB_SUMMARY)
    run_cycle(db, NOW)
    d = db.scalars(select(Decision)).one()
    t = d.proposal["tested"]
    assert t["trades"] == 140 and t["win_rate"] == 52.1 and t["expectancy_r"] == 0.21 and t["profit_factor"] == 1.4
    assert t["from"] == LAB_SUMMARY["split_time"]
    row = client.get("/api/trading/decisions", headers=auth).json()["items"][0]
    assert row["proposal"]["tested"]["win_rate"] == 52.1
    item = client.get("/api/trading/eligible", headers=auth).json()["items"][0]
    assert item["tested"]["win_rate"] == 52.1 and item["tested"]["trades"] == 140


def test_tested_odds_text_and_missing_data():
    from types import SimpleNamespace
    from app.trading.odds import odds_text, tested_odds
    assert tested_odds(None) is None
    no_trades = SimpleNamespace(id=1, verdict="insufficient_trades", period_end=NOW, summary={"out_of_sample": {"trades": 0}})
    assert tested_odds(no_trades) is None and odds_text(None) == ""
    run = SimpleNamespace(id=2, verdict="promising", period_end=NOW, summary=LAB_SUMMARY)
    assert odds_text(tested_odds(run)) == "Tested on unseen prices: won 52.1% of 140 trades, average +0.21R per trade."
