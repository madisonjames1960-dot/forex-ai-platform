"""Analytics, kept apart by where the results came from. Backtest, paper, demo, real money and signals are never
mixed, because a result in one says little about another (simulated fills vs a broker's real fills).

- source_of(broker name): paper | signals | demo (<kind>_practice) | real (<kind>_live)
- summary(): metrics, equity + drawdown, results by strategy, pair, timeframe, session, week, month and exit,
  best and worst trades.
- compare(): for each strategy and pair, the Lab's unseen-data results next to what happened in paper, demo,
  real money and signals: the quickest way to see whether a strategy behaves as tested.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np

from app.backtest.metrics import session_of

SOURCES = ("paper", "demo", "real", "signals")
LABELS = {
    "backtest": "Backtest: the Strategy Lab's results on prices the strategy never saw while being tuned (simulated).",
    "paper": "Paper: pretend money, simulated fills at live prices.",
    "demo": "Demo: a broker's practice account. Real broker fills, pretend money.",
    "real": "Real money: your broker's own fills and profit or loss.",
    "signals": "Signals: followed at live prices. Your own result depends on whether and how you placed each one.",
}
TITLES = {"backtest": "Backtest", "paper": "Paper", "demo": "Demo", "real": "Real money", "signals": "Signals"}


def source_of(broker: str | None) -> str:
    if not broker or broker == "paper":
        return "paper"
    if broker == "signals":
        return "signals"
    return "real" if broker.endswith("_live") else "demo"


def _r(p) -> float:
    return float(p.r) if p.r is not None else 0.0


def _pnl(p) -> float:
    return float(p.pnl_usd) if p.pnl_usd is not None else 0.0


def _stats(v: list) -> dict:
    return {"trades": len(v), "win_rate": round(sum(1 for p in v if _pnl(p) > 0) / len(v) * 100, 1),
            "expectancy_r": round(float(np.mean([_r(p) for p in v])), 3), "net_usd": round(sum(_pnl(p) for p in v), 2)}


def group(ps: list, key) -> dict:
    g: dict = {}
    for p in ps:
        g.setdefault(key(p), []).append(p)
    return {k: _stats(v) for k, v in sorted(g.items())}


def week_of(t: datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def metrics(closed: list) -> dict:
    n = len(closed)
    m: dict = {"trades": n}
    if not n:
        return m
    pnl = [_pnl(p) for p in closed]
    rs = [_r(p) for p in closed]
    wins, losses = [x for x in pnl if x > 0], [-x for x in pnl if x <= 0]
    streak = worst = 0
    for x in pnl:
        streak = streak + 1 if x <= 0 else 0
        worst = max(worst, streak)
    m |= {"win_rate": round(len(wins) / n * 100, 1),
          "profit_factor": round(sum(wins) / sum(losses), 3) if losses and sum(losses) > 0 else None,
          "expectancy_r": round(float(np.mean(rs)), 3), "net_usd": round(sum(pnl), 2),
          "avg_win_usd": round(float(np.mean(wins)), 2) if wins else None,
          "avg_loss_usd": round(-float(np.mean(losses)), 2) if losses else None,
          "max_consecutive_losses": worst, "total_costs_usd": round(sum(float(p.cost_usd or 0) for p in closed), 2),
          "avg_mfe_pips": round(float(np.mean([float(p.mfe_pips or 0) for p in closed])), 1),
          "avg_mae_pips": round(float(np.mean([float(p.mae_pips or 0) for p in closed])), 1)}
    slips = [p.memory["slippage_pips"] for p in closed if p.memory and p.memory.get("slippage_pips") is not None]
    if slips:
        m["avg_entry_slippage_pips"] = round(float(np.mean(slips)), 2)
    return m


def _trade_row(p, names: dict) -> dict:
    return {"id": p.id, "pair": p.instrument.replace("_", "/"), "side": "Buy" if p.direction == 1 else "Sell",
            "strategy": names.get(p.strategy, p.strategy), "closed_at": p.closed_at.isoformat() if p.closed_at else None,
            "r": round(_r(p), 2), "pnl_usd": round(_pnl(p), 2), "exit_reason": p.exit_reason}


def equity_curve(snaps: list) -> tuple[list, list, float]:
    step = max(1, len(snaps) // 400)
    eq = [{"time": int(s.time.timestamp()), "value": float(s.equity)} for s in snaps[::step]]
    if snaps and (not eq or eq[-1]["time"] != int(snaps[-1].time.timestamp())):
        eq.append({"time": int(snaps[-1].time.timestamp()), "value": float(snaps[-1].equity)})
    peak, dd_series, max_dd = 0.0, [], 0.0
    for pt in eq:
        peak = max(peak, pt["value"])
        dd = (1 - pt["value"] / peak) * 100 if peak else 0
        max_dd = max(max_dd, dd)
        dd_series.append({"time": pt["time"], "value": round(-dd, 3)})
    return eq, dd_series, round(max_dd, 2)


def summary(closed: list, snaps: list, names: dict) -> dict:
    """Everything for one source. `closed` = its closed positions (oldest first); `snaps` = equity snapshots of the
    account to draw (one broker only, so two accounts' balances are never added together)."""
    eq, dd, max_dd = equity_curve(snaps)
    m = metrics(closed)
    m["max_drawdown_pct"] = max_dd
    ranked = sorted(closed, key=_r)
    return {"metrics": m, "equity": eq, "drawdown": dd,
            "by_strategy": group(closed, lambda p: names.get(p.strategy, p.strategy)),
            "by_pair": group(closed, lambda p: p.instrument.replace("_", "/")),
            "by_timeframe": group(closed, lambda p: "H1"),  # every strategy trades on closed 1-hour candles
            "by_session": group(closed, lambda p: session_of(p.opened_at.hour)),
            "by_week": group([p for p in closed if p.closed_at], lambda p: week_of(p.closed_at)),
            "by_month": group([p for p in closed if p.closed_at], lambda p: p.closed_at.strftime("%Y-%m")),
            "by_exit": group(closed, lambda p: p.exit_reason or "?"),
            "best": [_trade_row(p, names) for p in reversed(ranked[-5:])],
            "worst": [_trade_row(p, names) for p in ranked[:5]]}


def backtest_rows(latest_runs: dict, names: dict) -> list[dict]:
    """The latest Lab run per strategy and pair, unseen-data part only."""
    out = []
    for (strategy, instrument), r in sorted(latest_runs.items()):
        oos = (r.summary or {}).get("out_of_sample") or {}
        out.append({"strategy": names.get(strategy, strategy), "strategy_key": strategy, "pair": instrument.replace("_", "/"),
                    "verdict": r.verdict, "trades": oos.get("trades") or 0, "win_rate": oos.get("win_rate"),
                    "expectancy_r": oos.get("expectancy_r"), "profit_factor": oos.get("profit_factor"),
                    "max_drawdown_pct": oos.get("max_drawdown_pct"), "by_session": oos.get("by_session") or {},
                    "run_id": r.id})
    return out


def compare(closed_all: list, latest_runs: dict, names: dict) -> list[dict]:
    """Per strategy and pair: Lab (unseen data) vs paper / demo / real / signals, side by side."""
    keys = {(p.strategy, p.instrument) for p in closed_all} | {k for k, r in latest_runs.items() if r.verdict == "promising"}
    rows = []
    for strategy, instrument in sorted(keys):
        run = latest_runs.get((strategy, instrument))
        oos = ((run.summary or {}).get("out_of_sample") or {}) if run else {}
        row = {"strategy": names.get(strategy, strategy), "pair": instrument.replace("_", "/"),
               "backtest": {"trades": oos.get("trades") or 0, "win_rate": oos.get("win_rate"),
                            "expectancy_r": oos.get("expectancy_r")} if run else None}
        for src in SOURCES:
            v = [p for p in closed_all if p.strategy == strategy and p.instrument == instrument and source_of(p.broker) == src]
            row[src] = _stats(v) if v else None
        exp = row["backtest"]["expectancy_r"] if row["backtest"] else None
        practiced = [row[s] for s in ("demo", "paper") if row[s] and row[s]["trades"] >= 10]
        if exp is not None and practiced:
            live_exp = practiced[0]["expectancy_r"]
            row["health"] = ("as_tested" if live_exp >= exp * 0.5 and live_exp > 0 else
                             "weaker" if live_exp > 0 else "losing")
        else:
            row["health"] = "too_early"
        rows.append(row)
    return rows
