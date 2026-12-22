"""Lab failure diagnosis and per-lot commission."""
import numpy as np
import pandas as pd

from app.backtest.engine import Costs, run
from app.lab.diagnose import diagnose, report
from app.strategies.base import Signal, Strategy


def summ(is_exp, oos_exp, n=100, costs_usd=500.0, stab=0.8, stress=None, years=None):
    oos = {"trades": n, "expectancy_r": oos_exp, "total_costs_usd": costs_usd, "profit_factor": 1.0, "by_year": years or {}}
    return {"in_sample": {"trades": 2 * n, "expectancy_r": is_exp, "total_costs_usd": 2 * costs_usd},
            "out_of_sample": oos, "stability": {"oos_profitable_share": stab}, "overfitting": {"score": 10},
            "cost_stress": {"expectancy_r": stress}}


def test_each_cause_is_named_with_its_numbers():
    # risk $50 a trade: $500 costs over 100 trades = $5 = 0.1R a trade
    assert diagnose(summ(0.1, 0.1, n=12))["main"] == "sample"
    assert diagnose(summ(-0.15, -0.12))["main"] == "logic"          # before costs: -0.05R / -0.02R
    d = diagnose(summ(0.08, 0.05))                                    # before costs +0.15R, after +0.05R
    assert d["main"] == "costs" and "costs take about 0.10R" in d["causes"][0]["evidence"]
    assert diagnose(summ(0.35, 0.12, costs_usd=0))["main"] == "overfit"
    yrs = {"2022": {"trades": 30, "expectancy_r": 0.4}, "2023": {"trades": 30, "expectancy_r": -0.3},
           "2024": {"trades": 30, "expectancy_r": 0.05}}
    assert diagnose(summ(0.12, 0.12, costs_usd=0, years=yrs))["main"] == "conditions"
    assert diagnose(summ(0.2, 0.2, costs_usd=0), verdict="promising")["main"] == "passed"


def test_win_rate_alone_never_passes():
    s = summ(-0.2, -0.2, costs_usd=0)
    s["out_of_sample"]["win_rate"] = 80.0  # high win rate, losing money
    assert diagnose(s)["main"] == "logic"


def test_report_counts_and_concludes():
    class R:
        def __init__(self, i, s):
            self.id, self.strategy, self.instrument, self.verdict, self.timeframe = i, "x", "EUR_USD", "rejected", "H1"
            self.summary, self.costs = s, {"risk_pct": 0.5}
    out = report([R(1, summ(-0.15, -0.12)), R(2, summ(0.08, 0.05))])
    assert out["counts"] == {"logic": 1, "costs": 1} and out["total"] == 2 and out["conclusion"]


class OneTrade(Strategy):
    def prepare(self, df, p):
        return {"c": df["close"].to_numpy()}

    def signal(self, i, a, p):
        return Signal(1, a["c"][i] - 5.0, a["c"][i] + 10.0, "t") if i == 30 else None


def test_commission_per_lot_uses_the_instruments_lot_size():
    idx = pd.date_range("2025-01-06", periods=80, freq="1h", tz="UTC")
    c = 2650 + np.arange(80) * 0.5
    df = pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1}, index=idx)
    s = OneTrade("one", "one", "1", "t", {}, warmup=5)
    base = run(df, s.prepare(df, {}), s, {}, "XAU_USD", Costs(slippage_pips=0))
    lot = run(df, s.prepare(df, {}), s, {}, "XAU_USD", Costs(slippage_pips=0, commission_per_lot=3.5))
    t0, t1 = base.trades[0], lot.trades[0]
    lots = t1.units / 100  # gold: 100 oz a lot
    assert abs((t0.pnl_usd - t1.pnl_usd) - 3.5 * 2 * lots) < 0.05
