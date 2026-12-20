"""Performance metrics. R = profit divided by the amount risked on that trade."""
import math

import numpy as np
import pandas as pd

from app.backtest.engine import Trade


def session_of(hour_utc: int) -> str:
    if hour_utc < 7:
        return "Asian (00-07 UTC)"
    if hour_utc < 12:
        return "London (07-12 UTC)"
    if hour_utc < 16:
        return "London/NY overlap (12-16 UTC)"
    if hour_utc < 21:
        return "New York (16-21 UTC)"
    return "Late (21-24 UTC)"


def _streaks(rs: list[float]) -> tuple[int, int]:
    best_w = best_l = w = l = 0
    for r in rs:
        if r > 0:
            w, l = w + 1, 0
        else:
            l, w = l + 1, 0
        best_w, best_l = max(best_w, w), max(best_l, l)
    return best_w, best_l


def _r(x, nd=3):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def _group(trades: list[Trade], key) -> dict:
    out = {}
    for t in trades:
        out.setdefault(key(t), []).append(t.r)
    return {k: {"trades": len(v), "win_rate": _r(sum(1 for r in v if r > 0) / len(v) * 100, 1),
                "expectancy_r": _r(np.mean(v))} for k, v in sorted(out.items())}


def compute(trades: list[Trade], equity: pd.Series, start_equity: float) -> dict:
    n = len(trades)
    base = {"trades": n}
    if n == 0:
        return base | {"win_rate": None, "profit_factor": None, "expectancy_r": None, "net_return_pct": 0.0,
                       "max_drawdown_pct": _r(_max_dd(equity), 2), "sharpe": None}
    rs = [t.r for t in trades]
    wins = [t.pnl_usd for t in trades if t.pnl_usd > 0]
    losses = [-t.pnl_usd for t in trades if t.pnl_usd <= 0]
    pf = (sum(wins) / sum(losses)) if losses and sum(losses) > 0 else None
    bw, bl = _streaks(rs)
    end_equity = float(equity.dropna().iloc[-1]) if len(equity.dropna()) else start_equity
    return base | {
        "win_rate": _r(len(wins) / n * 100, 1),
        "profit_factor": _r(pf),
        "expectancy_r": _r(np.mean(rs)),
        "avg_win_r": _r(np.mean([r for r in rs if r > 0])) if any(r > 0 for r in rs) else None,
        "avg_loss_r": _r(np.mean([r for r in rs if r <= 0])) if any(r <= 0 for r in rs) else None,
        "net_profit_usd": _r(sum(t.pnl_usd for t in trades), 2),
        "net_return_pct": _r((end_equity / start_equity - 1) * 100, 2),
        "max_drawdown_pct": _r(_max_dd(equity), 2),
        "sharpe": _r(_sharpe(equity), 2),
        "max_consecutive_wins": bw, "max_consecutive_losses": bl,
        "avg_bars_held": _r(np.mean([t.bars for t in trades]), 1),
        "total_costs_usd": _r(sum(t.cost_usd for t in trades), 2),
        "exit_reasons": {k: sum(1 for t in trades if t.exit_reason == k) for k in sorted({t.exit_reason for t in trades})},
        "sortino": _r(_sortino(equity), 2),
        "recovery_factor": _r(_recovery(trades, equity, start_equity), 2),
        "exposure_pct": _r(_exposure(trades, equity), 1),
        "consistency": _consistency(trades),
        "avg_nights_held": _r(np.mean([t.nights for t in trades]), 2),
        "swap_usd": _r(sum(t.swap_usd for t in trades), 2),
        "by_session": _group(trades, lambda t: session_of(t.entry_hour_utc)),
        "by_year": _group(trades, lambda t: t.entry_time[:4]),
        "by_direction": _group(trades, lambda t: "buy" if t.direction == 1 else "sell"),
    }


def _max_dd(equity: pd.Series) -> float:
    e = equity.dropna()
    if e.empty:
        return 0.0
    peak = e.cummax()
    return float(((e - peak) / peak).min() * -100)


def _sharpe(equity: pd.Series) -> float | None:
    """Annualised Sharpe from daily equity changes (risk-free rate taken as 0). Needs 60+ trading days."""
    daily = equity.dropna().resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    if len(daily) < 60 or rets.std() == 0 or len(rets) < 20:
        return None
    return float(rets.mean() / rets.std() * math.sqrt(252))


def _sortino(equity: pd.Series) -> float | None:
    """Like Sharpe, but only falls count as risk (rises are not punished). Daily equity, annualised."""
    daily = equity.dropna().resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    if len(daily) < 60 or len(rets) < 20:
        return None
    down = rets[rets < 0]
    dd = float(np.sqrt((down ** 2).sum() / len(rets))) if len(down) else 0.0
    return None if dd == 0 else float(rets.mean() / dd * math.sqrt(252))


def _recovery(trades, equity: pd.Series, start_equity: float) -> float | None:
    """Net profit divided by the largest fall in dollars. Above 2 = it earns back its worst fall comfortably."""
    e = equity.dropna()
    if e.empty:
        return None
    worst = float((e.cummax() - e).max())
    net = sum(t.pnl_usd for t in trades)
    return None if worst <= 0 else net / worst


def _exposure(trades, equity: pd.Series) -> float | None:
    """Share of the tested time a trade was open (%). Low exposure = less time carrying market risk."""
    bars = len(equity)
    return None if not bars else min(100.0, sum(t.bars for t in trades) / bars * 100)


def _consistency(trades) -> dict:
    """How evenly the result is spread over months, so one lucky month can't carry everything."""
    months: dict = {}
    for t in trades:
        months[t.exit_time[:7]] = months.get(t.exit_time[:7], 0.0) + t.r
    if not months:
        return {"months": 0}
    vals = list(months.values())
    total = sum(vals)
    best = max(vals)
    return {"months": len(vals), "positive_months_pct": _r(sum(1 for v in vals if v > 0) / len(vals) * 100, 1),
            "best_month_share_pct": _r(best / total * 100, 1) if total > 0 else None,
            "by_month_r": {k: _r(v, 2) for k, v in sorted(months.items())}}
