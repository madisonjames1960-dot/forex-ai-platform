"""Validation: is a strategy's result more than luck and curve-fitting?

1. In-sample / out-of-sample: parameters are chosen on the first 70% of history only, then tested
   once on the last 30%, which the choice never saw.
2. Walk-forward: the second half of history is cut into 4 windows. Before each window, parameters are
   re-chosen on the preceding stretch, then traded "blind" on the window. All blind trades are combined.
3. Parameter stability: what share of the parameter grid is profitable out-of-sample. If only one
   lucky setting works, the strategy is fragile.
4. Cost stress: the out-of-sample test again with 1.5x spread and 2x slippage.

Verdicts: rejected / weak / promising / insufficient_trades. Nothing is ever called "profitable":
every number is a historical simulation and must still pass paper trading.
"""
from dataclasses import replace

import numpy as np
import pandas as pd

from app.backtest import metrics
from app.backtest.engine import AccountSettings, Costs, run, trade_dicts
from app.strategies.base import Strategy

IS_FRACTION = 0.7
WF_WINDOWS = 4
MIN_TRADES = 30
MIN_SELECT_TRADES = 20


class Prepared:
    """Caches each parameter set's indicator arrays (computed once on the full history; all causal)."""

    def __init__(self, df: pd.DataFrame, strategy: Strategy):
        self.df, self.strategy, self._cache = df, strategy, {}

    def arrays(self, p: dict) -> dict:
        key = tuple(sorted(p.items()))
        if key not in self._cache:
            self._cache[key] = self.strategy.prepare(self.df, p)
        return self._cache[key]


def _run(prep: Prepared, p, inst, costs, acct, start, end):
    res = run(prep.df, prep.arrays(p), prep.strategy, p, inst, costs, acct, start, end)
    return res, metrics.compute(res.trades, res.equity, acct.start_equity)


def _select(prep, grid, inst, costs, acct, start, end):
    """Best expectancy among settings with enough trades; default params if none qualifies."""
    best, best_m, scored = grid[0], None, []
    for p in grid:
        _, m = _run(prep, p, inst, costs, acct, start, end)
        scored.append((p, m))
        if m["trades"] >= MIN_SELECT_TRADES and m["expectancy_r"] is not None and \
           (best_m is None or m["expectancy_r"] > best_m["expectancy_r"]):
            best, best_m = p, m
    if best_m is None:
        best_m = scored[0][1]
    return best, best_m, scored


def _downsample(eq: pd.Series, points: int = 300) -> list[dict]:
    e = eq.dropna()
    if e.empty:
        return []
    step = max(1, len(e) // points)
    s = e.iloc[::step]
    if s.index[-1] != e.index[-1]:
        s = pd.concat([s, e.iloc[-1:]])
    return [{"time": int(t.timestamp()), "value": round(float(v), 2)} for t, v in s.items()]


def validate(df: pd.DataFrame, strategy: Strategy, instrument: str, costs: Costs, acct: AccountSettings,
             progress=None) -> dict:
    n = len(df)
    prep = Prepared(df, strategy)
    grid = strategy.param_sets()
    split = int(n * IS_FRACTION)
    step = lambda f, msg: progress(f, msg) if progress else None  # noqa: E731

    # 1) choose on in-sample, test once out-of-sample
    step(0.05, "Choosing settings on in-sample data")
    chosen, is_m, is_scored = _select(prep, grid, instrument, costs, acct, 0, split)
    oos_res, oos_m = _run(prep, chosen, instrument, costs, acct, split, n)

    # 3) stability: every grid setting, out-of-sample
    step(0.35, "Checking parameter stability")
    oos_grid = [_run(prep, p, instrument, costs, acct, split, n)[1] for p in grid]
    traded = [m for m in oos_grid if m["trades"] >= 10 and m["expectancy_r"] is not None]
    stability = (sum(1 for m in traded if m["expectancy_r"] > 0) / len(traded)) if traded else None
    is_positive = sum(1 for _, m in is_scored if (m["expectancy_r"] or 0) > 0) / len(is_scored)

    # 2) walk-forward on the second half
    step(0.55, "Walk-forward testing")
    half = n // 2
    win = (n - half) // WF_WINDOWS
    wf_trades, wf_windows, train_exp = [], [], []
    wf_equity_parts = []
    acct_wf = acct
    for w in range(WF_WINDOWS):
        t0 = half + w * win
        t1 = n if w == WF_WINDOWS - 1 else t0 + win
        p_w, m_train, _ = _select(prep, grid, instrument, costs, acct, max(0, t0 - half), t0)
        res_w, m_test = _run(prep, p_w, instrument, costs, acct_wf, t0, t1)
        wf_trades += res_w.trades
        wf_equity_parts.append(res_w.equity)
        train_exp.append(m_train["expectancy_r"])
        wf_windows.append({"start": df.index[t0].isoformat(), "end": df.index[t1 - 1].isoformat(), "params": p_w,
                           "train_expectancy_r": m_train["expectancy_r"], "test_trades": m_test["trades"],
                           "test_expectancy_r": m_test["expectancy_r"], "test_profit_factor": m_test["profit_factor"]})
        step(0.55 + 0.3 * (w + 1) / WF_WINDOWS, f"Walk-forward window {w + 1}/{WF_WINDOWS}")
    wf_rs = [t.r for t in wf_trades]
    wf_m = {"trades": len(wf_trades),
            "expectancy_r": round(float(np.mean(wf_rs)), 3) if wf_rs else None,
            "win_rate": round(sum(1 for r in wf_rs if r > 0) / len(wf_rs) * 100, 1) if wf_rs else None}
    good_train = [e for e in train_exp if e is not None and e > 0]
    wf_eff = (wf_m["expectancy_r"] / float(np.mean(good_train))) if good_train and wf_m["expectancy_r"] is not None else None

    # 4) cost stress
    step(0.9, "Stress-testing costs")
    # pessimistic overnight financing too: a 0.5-pip charge every night held (Wednesday x3), whatever the direction
    stressed = replace(costs, spread_multiplier=costs.spread_multiplier * 1.5, slippage_pips=costs.slippage_pips * 2,
                       swap_pips_per_night=max(costs.swap_pips_per_night, 0.5))
    _, stress_m = _run(prep, chosen, instrument, stressed, acct, split, n)

    verdict, reasons = decide(oos_m, wf_m, stability, stress_m)
    overfit = overfitting(is_m, oos_m, wf_eff, stability)
    rec = recommendation(verdict, oos_m, stability, stress_m, overfit)
    full_res, _ = _run(prep, chosen, instrument, costs, acct, 0, n)
    return {
        "verdict": verdict, "reasons": reasons, "chosen_params": chosen,
        "overfitting": overfit, "recommendation": rec,
        "bars": n, "split_time": df.index[split].isoformat(),
        "in_sample": is_m, "out_of_sample": oos_m, "walk_forward": wf_m | {"efficiency": None if wf_eff is None else round(wf_eff, 2),
                                                                            "windows": wf_windows},
        "stability": {"oos_profitable_share": None if stability is None else round(stability, 2),
                      "is_profitable_share": round(is_positive, 2), "settings_tested": len(grid)},
        "cost_stress": {"expectancy_r": stress_m["expectancy_r"], "profit_factor": stress_m["profit_factor"],
                        "spread_multiplier": stressed.spread_multiplier, "slippage_pips": stressed.slippage_pips,
                        "swap_pips_per_night": stressed.swap_pips_per_night, "swap_usd": stress_m.get("swap_usd")},
        "equity_full": _downsample(full_res.equity),
        "equity_oos": _downsample(oos_res.equity),
        "oos_trades": trade_dicts(oos_res.trades[-300:]),
        "skipped_signals_oos": oos_res.skipped,
    }


def decide(oos: dict, wf: dict, stability: float | None, stress: dict) -> tuple[str, list[str]]:
    r = []
    if oos["trades"] < MIN_TRADES or wf["trades"] < MIN_TRADES:
        return "insufficient_trades", [f"Only {oos['trades']} out-of-sample and {wf['trades']} walk-forward trades; "
                                       f"at least {MIN_TRADES} each are needed to judge."]
    exp, pf, wfe = oos["expectancy_r"], oos["profit_factor"] or 0, wf["expectancy_r"]
    checks = [
        (exp is not None and exp >= 0.1, f"Out-of-sample expectancy {exp}R (need at least 0.10R)"),
        (pf >= 1.2, f"Out-of-sample profit factor {oos['profit_factor']} (need at least 1.2)"),
        (wfe is not None and wfe > 0.05, f"Walk-forward expectancy {wfe}R (need above 0.05R)"),
        (stability is not None and stability >= 0.6,
         f"{'n/a' if stability is None else round(stability * 100)}% of settings profitable out-of-sample (need 60%)"),
        ((stress["expectancy_r"] or -1) > 0, f"With 1.5x spread and 2x slippage: {stress['expectancy_r']}R (need above 0)"),
        ((oos["max_drawdown_pct"] or 0) <= 25, f"Out-of-sample max drawdown {oos['max_drawdown_pct']}% (limit 25%)"),
    ]
    for passed, text in checks:
        r.append(("PASS: " if passed else "FAIL: ") + text)
    if exp is None or exp <= 0 or pf < 1.0 or wfe is None or wfe <= 0:
        return "rejected", r
    if all(p for p, _ in checks):
        return "promising", r
    return "weak", r


def overfitting(is_m: dict, oos_m: dict, wf_eff: float | None, stability: float | None) -> dict:
    """0-100: how likely the result is curve-fitted to history (higher = worse). Three parts:
    - drop from in-sample to unseen data (40),
    - walk-forward efficiency: blind results vs training results (30),
    - fragility: share of nearby settings that lose on unseen data (30)."""
    parts = {}
    ie, oe = is_m.get("expectancy_r"), oos_m.get("expectancy_r")
    if ie is not None and ie > 0 and oe is not None:
        parts["in_vs_out_drop"] = round(min(1.0, max(0.0, 1 - oe / ie)) * 40, 1)
    else:
        parts["in_vs_out_drop"] = 40.0
    parts["walk_forward"] = 30.0 if wf_eff is None else round((1 - min(1.0, max(0.0, wf_eff))) * 30, 1)
    parts["fragility"] = 30.0 if stability is None else round((1 - stability) * 30, 1)
    score = round(sum(parts.values()), 1)
    level = "low" if score < 35 else "medium" if score < 60 else "high"
    return {"score": score, "level": level, "parts": parts,
            "meaning": {"low": "Results held up on data the strategy never saw.",
                        "medium": "Some of the result may be luck or fitted to the past; watch it closely.",
                        "high": "Most of the result looks fitted to the past; do not trust it."}[level]}


def recommendation(verdict: str, oos: dict, stability: float | None, stress: dict, overfit: dict) -> dict:
    """approve / monitor / modify / reject, with the reason. 'Approve' only ever means paper (demo) trading."""
    if verdict == "rejected" or overfit["level"] == "high":
        why = "Fails on unseen data." if verdict == "rejected" else "Result looks fitted to the past (overfitting score high)."
        return {"action": "reject", "text": why + " Do not trade it."}
    if verdict == "insufficient_trades":
        return {"action": "monitor", "text": "Too few trades to judge. Test on more history or more pairs before deciding."}
    if verdict == "promising" and overfit["level"] == "low":
        return {"action": "approve", "text": "Passed every check. Approved for paper (demo) trading only; "
                                             "real money still needs a good demo record."}
    if (stress.get("expectancy_r") or -1) <= 0:
        return {"action": "modify", "text": "Only works with low costs. Trade less often, aim for bigger targets, "
                                            "or avoid holding overnight, then test again."}
    if stability is not None and stability < 0.6:
        return {"action": "modify", "text": "Only a few settings work, so it is fragile. Simplify the rules or "
                                            "widen the stop/target choices, then test again."}
    return {"action": "monitor", "text": "Mostly good but not every check passed. Watch it in paper trading "
                                         "before relying on it."}
