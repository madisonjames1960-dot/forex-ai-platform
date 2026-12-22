"""Why did a Lab test fail? Reads only the numbers the test stored; changes nothing.

For each test it checks five possible causes, each with its evidence:
  sample     - too few trades on unseen data to judge (fewer than 30)
  logic      - no edge even BEFORE costs, on both the tuning and the unseen data: the rules themselves don't work here
  costs      - an edge before costs that spread, commission and slippage eat (or that dies when costs rise a little)
  overfit    - good on the tuning data, much worse on unseen data, or only a few settings work
  conditions - works in some years and loses in others: depends on the market's mood
The main cause is the first that applies in that order (an unjudgeable sample comes first; a rule with no edge
before costs can't be rescued by cheaper costs, and so on). Win rate alone is never used to call anything good.
"""
from app.backtest.engine import AccountSettings

MIN_OOS_TRADES = 30
PASS_EXPECTANCY = 0.10  # the Lab's own bar for unseen-data expectancy (R per trade)

CAUSE_TEXT = {
    "sample": "Too few trades to judge",
    "logic": "Strategy logic: no edge even before costs",
    "costs": "Transaction costs eat the edge",
    "overfit": "Overfitting: fitted to the past",
    "conditions": "Market conditions: works only in some periods",
    "passed": "No problem found",
}


def _cost_r(m: dict, risk_usd: float) -> float | None:
    n = m.get("trades") or 0
    if not n or m.get("total_costs_usd") is None or risk_usd <= 0:
        return None
    return float(m["total_costs_usd"]) / n / risk_usd


def _years(m: dict) -> dict:
    return {y: v for y, v in (m.get("by_year") or {}).items() if (v.get("trades") or 0) >= 5}


def diagnose(summary: dict, costs: dict | None = None, verdict: str | None = None) -> dict:
    s = summary or {}
    is_m, oos = s.get("in_sample") or {}, s.get("out_of_sample") or {}
    risk_pct = float((costs or {}).get("risk_pct") or AccountSettings().risk_pct)
    risk_usd = AccountSettings().start_equity * risk_pct / 100  # costs in R: approximate (equity moves a little)
    n = oos.get("trades") or 0
    exp_oos, exp_is = oos.get("expectancy_r"), is_m.get("expectancy_r")
    c_oos, c_is = _cost_r(oos, risk_usd), _cost_r(is_m, risk_usd)
    gross_oos = None if exp_oos is None or c_oos is None else exp_oos + c_oos
    gross_is = None if exp_is is None or c_is is None else exp_is + c_is
    stab = (s.get("stability") or {}).get("oos_profitable_share")
    over = (s.get("overfitting") or {}).get("score")
    stress = (s.get("cost_stress") or {}).get("expectancy_r")
    causes = []

    if n < MIN_OOS_TRADES:
        causes.append({"cause": "sample", "evidence": f"Only {n} trades on unseen data (need {MIN_OOS_TRADES}+ to judge)."})
    if gross_oos is not None and gross_is is not None and gross_oos <= 0.02 and gross_is <= 0.02:
        causes.append({"cause": "logic", "evidence": f"Before costs it earns {gross_is:+.2f}R per trade on tuning data and "
                                                     f"{gross_oos:+.2f}R on unseen data: no edge to protect."})
    if gross_oos is not None and exp_oos is not None and gross_oos >= PASS_EXPECTANCY > exp_oos:
        causes.append({"cause": "costs", "evidence": f"Before costs {gross_oos:+.2f}R per trade, after costs {exp_oos:+.2f}R: "
                                                     f"costs take about {c_oos:.2f}R of every trade."})
    elif stress is not None and exp_oos is not None and exp_oos > 0 >= stress:
        causes.append({"cause": "costs", "evidence": f"Profitable at normal costs ({exp_oos:+.2f}R) but loses when costs "
                                                     f"rise 50% ({stress:+.2f}R): the edge is thinner than the costs."})
    if exp_is is not None and exp_oos is not None and (exp_is - exp_oos >= 0.10 and exp_is > 0):
        causes.append({"cause": "overfit", "evidence": f"{exp_is:+.2f}R per trade on tuning data fell to {exp_oos:+.2f}R on "
                                                       "unseen data."})
    elif stab is not None and stab < 0.6 and exp_oos is not None and exp_oos > 0:
        causes.append({"cause": "overfit", "evidence": f"Only {round(stab * 100)}% of the settings tested were profitable "
                                                       "on unseen data: the result hangs on one lucky setting."})
    elif over is not None and over >= 50:
        causes.append({"cause": "overfit", "evidence": f"Overfitting score {over} of 100."})
    yrs = _years(is_m) | _years(oos)
    good = [y for y, v in yrs.items() if (v.get("expectancy_r") or 0) >= 0.15]
    bad = [y for y, v in yrs.items() if (v.get("expectancy_r") or 0) <= -0.15]
    if len(yrs) >= 3 and good and bad:
        causes.append({"cause": "conditions", "evidence": f"Good years {', '.join(sorted(good))}; losing years "
                                                          f"{', '.join(sorted(bad))}."})
    order = ["sample", "logic", "costs", "overfit", "conditions"]
    causes.sort(key=lambda c: order.index(c["cause"]))
    main = causes[0]["cause"] if causes else ("passed" if verdict == "promising" else "unclear")
    return {"main": main, "main_text": CAUSE_TEXT.get(main, "No single clear cause"), "causes": causes,
            "numbers": {"oos_trades": n, "oos_expectancy_r": exp_oos, "is_expectancy_r": exp_is,
                        "oos_gross_expectancy_r": None if gross_oos is None else round(gross_oos, 3),
                        "oos_cost_r_per_trade": None if c_oos is None else round(c_oos, 3),
                        "oos_profit_factor": oos.get("profit_factor"), "oos_win_rate": oos.get("win_rate"),
                        "oos_avg_win_r": oos.get("avg_win_r"), "oos_avg_loss_r": oos.get("avg_loss_r"),
                        "oos_max_drawdown_pct": oos.get("max_drawdown_pct"),
                        "walk_forward_expectancy_r": (s.get("walk_forward") or {}).get("expectancy_r"),
                        "stressed_expectancy_r": stress, "settings_profitable_share": stab, "overfitting_score": over}}


def report(runs: list) -> dict:
    """All the latest tests together: how many fail for each main cause, by strategy, with a plain conclusion."""
    rows, counts, by_strategy = [], {}, {}
    for r in runs:
        d = diagnose(r.summary, r.costs, r.verdict)
        rows.append({"run_id": r.id, "strategy": r.strategy, "instrument": r.instrument, "verdict": r.verdict,
                     "timeframe": r.timeframe, **d})
        counts[d["main"]] = counts.get(d["main"], 0) + 1
        bs = by_strategy.setdefault(r.strategy, {})
        bs[d["main"]] = bs.get(d["main"], 0) + 1
    total = len(rows)
    lines = []
    for cause, k in sorted(counts.items(), key=lambda kv: -kv[1]):
        lines.append(f"{k} of {total}: {CAUSE_TEXT.get(cause, cause)}.")
    any_gross = [x for x in rows if (x["numbers"]["oos_gross_expectancy_r"] or -1) >= PASS_EXPECTANCY]
    if total:
        lines.append(f"{len(any_gross)} of {total} show at least {PASS_EXPECTANCY}R per trade on unseen data even before "
                     "costs, which is the most any change of costs or execution could rescue.")
    return {"total": total, "counts": counts, "by_strategy": by_strategy, "conclusion": lines,
            "causes": CAUSE_TEXT, "runs": rows}
