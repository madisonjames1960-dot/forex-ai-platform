"""Backtest engine rules checked on hand-built candles, plus no-look-ahead checks for every strategy."""
import numpy as np
import pandas as pd
import pytest

from app.backtest import metrics
from app.backtest.engine import AccountSettings, Costs, run
from app.backtest.validation import decide, validate
from app.strategies.base import Signal, Strategy, confirmed_swings
from app.strategies.library import STRATEGIES


def candles(rows, spread=0.0002, start="2026-03-02 00:00"):
    """rows: (open, high, low, close)"""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                      index=pd.date_range(start, periods=len(rows), freq="h", tz="UTC"))
    df["spread"] = spread
    return df


class OneShot(Strategy):
    """Test strategy: one signal at a chosen bar."""

    def prepare(self, df, p):
        return {}

    def signal(self, i, a, p):
        if i == p["at"]:
            return Signal(p["dir"], p["stop"], p["target"], "test", p.get("max_bars"))
        return None


def one(at, d, stop, target, max_bars=None):
    s = OneShot("t", "t", "0", "", {}, warmup=0)
    return s, {"at": at, "dir": d, "stop": stop, "target": target, "max_bars": max_bars}


FLAT = (1.1000, 1.1005, 1.0995, 1.1000)
NO_SLIP = Costs(slippage_pips=0.0)


def test_entry_next_open_at_ask_and_target_hit():
    df = candles([FLAT, FLAT, (1.1010, 1.1015, 1.1005, 1.1010), (1.1010, 1.1060, 1.1008, 1.1050), FLAT])
    s, p = one(1, 1, 1.0980, 1.1050)
    res = run(df, {}, s, p, "EUR_USD", NO_SLIP, AccountSettings(risk_pct=1.0))
    t = res.trades[0]
    assert t.entry_time.startswith("2026-03-02T02")  # signal at bar 1 -> entry at bar 2 open
    assert t.entry == pytest.approx(1.1011)  # open 1.1010 + half spread 0.0001
    assert t.exit_reason == "target" and t.exit == pytest.approx(1.1050)
    # risk = 1% of 10,000 = $100; stop distance 0.0031 -> 32,258 units
    assert t.units == 32258 and t.r == pytest.approx((1.1050 - 1.1011) / (1.1011 - 1.0980), rel=1e-3)


def test_stop_first_when_bar_hits_both():
    df = candles([FLAT, FLAT, FLAT, (1.1000, 1.1100, 1.0900, 1.1000), FLAT])
    s, p = one(1, 1, 1.0950, 1.1050)
    t = run(df, {}, s, p, "EUR_USD", NO_SLIP).trades[0]
    assert t.exit_reason == "stop" and t.exit == pytest.approx(1.0950) and t.r == pytest.approx(-1.0, abs=0.01)


def test_gap_through_stop_fills_at_worse_open():
    df = candles([FLAT, FLAT, FLAT, (1.0900, 1.0910, 1.0890, 1.0900), FLAT])
    s, p = one(1, 1, 1.0950, 1.1100)
    t = run(df, {}, s, p, "EUR_USD", NO_SLIP).trades[0]
    assert t.exit_reason == "stop (gap)" and t.exit == pytest.approx(1.0899) and t.r < -1.0


def test_short_with_slippage_and_time_exit():
    df = candles([FLAT] * 8)
    s, p = one(1, -1, 1.1100, 1.0900, max_bars=3)
    t = run(df, {}, s, p, "EUR_USD", Costs(slippage_pips=0.5)).trades[0]
    assert t.direction == -1 and t.entry == pytest.approx(1.1000 - 0.0001 - 0.00005)  # sell at bid minus slippage
    assert t.exit_reason == "time" and t.bars == 3 and t.pnl_usd < 0  # flat market: costs make it a loss


def test_usd_jpy_profit_converted_to_usd():
    jflat = (150.00, 150.05, 149.95, 150.00)
    df = candles([jflat, jflat, jflat, (150.00, 151.10, 149.98, 151.00), jflat], spread=1e-9)  # 0 would mean "unknown"
    s, p = one(1, 1, 149.00, 151.00)
    t = run(df, {}, s, p, "USD_JPY", NO_SLIP, AccountSettings(risk_pct=1.0)).trades[0]
    # risk $100: 1 yen per unit at stop 149 -> 1/149 USD -> 14,900 units; win 1 yen/unit -> 14,900 JPY / 151
    assert t.units in (14899, 14900)  # size is rounded down, never up
    assert t.pnl_usd == pytest.approx(t.units * 1.0 / 151, rel=1e-4)


def test_gap_past_target_fills_only_at_target():
    df = candles([FLAT, FLAT, FLAT, (1.1200, 1.1210, 1.1190, 1.1200), FLAT])
    s, p = one(1, 1, 1.0950, 1.1050)
    t = run(df, {}, s, p, "EUR_USD", NO_SLIP).trades[0]
    assert t.exit_reason == "target (gap)" and t.exit == pytest.approx(1.1050)


def test_signal_void_if_open_gaps_past_stop():
    df = candles([FLAT, FLAT, (1.0900, 1.0905, 1.0895, 1.0900), FLAT])
    s, p = one(1, 1, 1.0950, 1.1050)
    res = run(df, {}, s, p, "EUR_USD", NO_SLIP)
    assert res.trades == [] and res.skipped == 1


def test_leverage_cap():
    df = candles([FLAT, FLAT, FLAT, (1.1000, 1.1010, 1.0999, 1.1005), FLAT], spread=0.0)
    s, p = one(1, 1, 1.0999, 1.1300)  # 1-pip stop would need huge size
    t = run(df, {}, s, p, "EUR_USD", NO_SLIP, AccountSettings(risk_pct=1.0, max_leverage=20)).trades[0]
    assert t.units * 1.1 <= 10_000 * 20 + 1


def test_metrics_basic():
    df = candles([FLAT, FLAT, (1.1010, 1.1015, 1.1005, 1.1010), (1.1010, 1.1060, 1.1008, 1.1050), FLAT])
    s, p = one(1, 1, 1.0980, 1.1050)
    res = run(df, {}, s, p, "EUR_USD", NO_SLIP)
    m = metrics.compute(res.trades, res.equity, 10_000)
    assert m["trades"] == 1 and m["win_rate"] == 100.0 and m["profit_factor"] is None and m["net_return_pct"] > 0


def market(n=3000, seed=7):
    rng = np.random.default_rng(seed)
    c = 1.1 + np.cumsum(rng.normal(0, 0.0012, n)) + 0.02 * np.sin(np.arange(n) / 150)
    o = np.r_[c[0], c[:-1]]
    hi = np.maximum(o, c) + np.abs(rng.normal(0, 0.0006, n))
    lo = np.minimum(o, c) - np.abs(rng.normal(0, 0.0006, n))
    df = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c},
                      index=pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC"))
    df["spread"] = 0.00012
    return df


def test_confirmed_swings_never_use_future():
    df = market(600)
    full = confirmed_swings(df, 3)
    for cut in (250, 400, 599):
        part = confirmed_swings(df.iloc[:cut], 3)
        for k in full:
            assert np.allclose(part[k], full[k][:cut], equal_nan=True)


@pytest.mark.parametrize("key", list(STRATEGIES))
def test_strategies_have_no_lookahead(key):
    """A signal at bar i must be the same whether or not later candles exist."""
    s = STRATEGIES[key]
    df = market(1200)
    p = s.default_params
    full = s.prepare(df, p)
    full_sigs = {i: s.signal(i, full, p) for i in range(s.warmup, len(df))}
    for cut in (700, 950, 1199):
        part = s.prepare(df.iloc[:cut + 1], p)
        for i in range(s.warmup, cut + 1):
            assert s.signal(i, part, p) == full_sigs[i], f"{key}: bar {i} changed when future data was added"


@pytest.mark.parametrize("key", [k for k, s in STRATEGIES.items() if s.timeframe == "H1"])  # SLP (15-min): test_slp.py
def test_strategies_trade_and_stops_are_sane(key):
    s = STRATEGIES[key]
    df = market(3000)
    res = run(df, s.prepare(df, s.default_params), s, s.default_params, "EUR_USD")
    assert len(res.trades) > 0, f"{key} never traded on 3000 bars"
    for t in res.trades:
        assert (t.entry - t.stop) * t.direction > 0
        assert t.r >= -3.0  # no loss far beyond the stop on these gap-free candles


def test_validate_runs_and_verdict_rules():
    s = STRATEGIES["trend_following"]
    out = validate(market(3000), s, "EUR_USD", Costs(), AccountSettings())
    assert out["verdict"] in ("rejected", "weak", "promising", "insufficient_trades")
    assert len(out["walk_forward"]["windows"]) == 4 and out["equity_full"]
    few = {"trades": 5, "expectancy_r": 0.5, "profit_factor": 2.0, "max_drawdown_pct": 3}
    assert decide(few, {"trades": 5, "expectancy_r": 0.4}, 1.0, {"expectancy_r": 0.3})[0] == "insufficient_trades"
    good = {"trades": 80, "expectancy_r": 0.25, "profit_factor": 1.5, "max_drawdown_pct": 8}
    assert decide(good, {"trades": 60, "expectancy_r": 0.15}, 0.8, {"expectancy_r": 0.1})[0] == "promising"
    assert decide(good, {"trades": 60, "expectancy_r": 0.15}, 0.3, {"expectancy_r": 0.1})[0] == "weak"
    bad = good | {"expectancy_r": -0.05, "profit_factor": 0.9}
    assert decide(bad, {"trades": 60, "expectancy_r": 0.15}, 0.8, {"expectancy_r": 0.1})[0] == "rejected"


# ---------------- Phase C: richer Lab scoring ----------------

def test_rollovers_count_wednesday_triple_and_skip_weekend():
    from app.backtest.engine import rollovers
    t = lambda d, h: pd.Timestamp(f"2026-12-{d:02d} {h:02d}:00", tz="UTC")  # noqa: E731  (Dec 14 2026 = Monday)
    assert rollovers(t(14, 10), t(14, 20)) == 0           # same day, before 21:00
    assert rollovers(t(14, 10), t(15, 10)) == 1           # Monday night
    assert rollovers(t(16, 10), t(17, 10)) == 3           # Wednesday night = 3
    assert rollovers(t(18, 22), t(21, 10)) == 0           # Friday after rollover -> Monday morning: none
    assert rollovers(t(14, 10), t(21, 10)) == 7           # Mon..Fri nights = 1+1+3+1+1


def test_new_metrics_and_swap_stress():
    s = STRATEGIES["trend_following"]
    out = validate(market(3000), s, "EUR_USD", Costs(), AccountSettings())
    m = out["out_of_sample"]
    if m["trades"]:
        for k in ("sortino", "recovery_factor", "exposure_pct", "consistency", "avg_nights_held", "swap_usd"):
            assert k in m
        assert 0 <= m["exposure_pct"] <= 100 and m["swap_usd"] == 0   # normal run: swap not modelled
    assert out["cost_stress"]["swap_pips_per_night"] == 0.5
    assert out["overfitting"]["level"] in ("low", "medium", "high") and 0 <= out["overfitting"]["score"] <= 100
    assert out["recommendation"]["action"] in ("approve", "monitor", "modify", "reject")


def test_overfitting_score_and_recommendation():
    from app.backtest.validation import overfitting, recommendation
    solid = overfitting({"expectancy_r": 0.3}, {"expectancy_r": 0.27}, 0.9, 0.9)
    assert solid["level"] == "low"
    fitted = overfitting({"expectancy_r": 0.6}, {"expectancy_r": 0.05}, 0.1, 0.2)
    assert fitted["level"] == "high"
    ok_oos = {"expectancy_r": 0.2}
    assert recommendation("promising", ok_oos, 0.9, {"expectancy_r": 0.1}, solid)["action"] == "approve"
    assert recommendation("promising", ok_oos, 0.9, {"expectancy_r": 0.1}, fitted)["action"] == "reject"
    assert recommendation("weak", ok_oos, 0.9, {"expectancy_r": -0.1}, solid)["action"] == "modify"
    assert recommendation("weak", ok_oos, 0.4, {"expectancy_r": 0.1}, solid)["action"] == "modify"
    assert recommendation("insufficient_trades", ok_oos, None, {}, solid)["action"] == "monitor"
    assert "paper" in recommendation("promising", ok_oos, 0.9, {"expectancy_r": 0.1}, solid)["text"]
