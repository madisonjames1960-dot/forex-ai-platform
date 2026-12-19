"""Strategy health monitor: is each running strategy behaving like it did in its Lab test?

Rules (deterministic, no AI). It never changes a strategy, its settings or its risk. It only reports and
recommends; switching a strategy off stays the user's choice on the Trading page.

- Results are kept apart by where they came from: paper (pretend money), practice (demo money at a broker),
  real money. They are never added together, and Lab (simulation) numbers are shown next to them, not mixed in.
- Fewer than 10 closed trades: "too early". Nothing can be judged from so few trades.
- Drift check: the average result (in R, units of the amount risked) of the latest trades (up to 20) is compared
  with the Lab test's result on unseen prices. If it is lower by more than 2 standard errors (roughly: worse than
  random bad luck usually explains), status "needs review"; by more than 1.5, "watch".
- Losing streak: if the current run of losses would happen less than 1 time in 50 at the Lab test's win rate,
  at least "watch"; less than 1 in 200, "needs review".
- 30 or more trades and losing money overall (average R below 0 and profit factor below 1): "needs review".
"""
import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import BacktestRun, Decision, Position, StrategyDeployment
from app.intel.plain import SOURCES, pair, source_of_broker

MIN_TRADES = 10
RECENT = 20

STATUS_TEXT = {"too_early": "Too early to judge", "healthy": "Behaving as tested", "watch": "Worth watching",
               "needs_review": "Needs review", "no_test": "No Lab test to compare with"}


def metrics(trades: list[dict]) -> dict:
    """trades: dicts with r, pnl_usd, cost_usd, closed_at (oldest first)."""
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    rs = [float(t["r"] or 0) for t in trades]
    pnl = [float(t["pnl_usd"] or 0) for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [-p for p in pnl if p <= 0]
    won, lost = sum(wins), sum(losses)
    # Drawdown on the running total of results in R (independent of account size).
    run = peak = dd = 0.0
    for r in rs:
        run += r
        peak = max(peak, run)
        dd = max(dd, peak - run)
    streak = best = 0
    for r in rs:
        streak = streak + 1 if r <= 0 else 0
        best = max(best, streak)
    cur = 0
    for r in reversed(rs):
        if r > 0:
            break
        cur += 1
    return {"trades": n, "wins": len(wins), "losses": len(losses),
            "win_rate": round(len(wins) / n * 100, 1),
            "avg_win_usd": round(won / len(wins), 2) if wins else None,
            "avg_loss_usd": round(-lost / len(losses), 2) if losses else None,
            "avg_r": round(sum(rs) / n, 3),
            "profit_factor": round(won / lost, 2) if lost > 0 else None,
            "total_usd": round(sum(pnl), 2), "total_r": round(sum(rs), 2),
            "max_drawdown_r": round(dd, 2), "costs_usd": round(sum(float(t.get("cost_usd") or 0) for t in trades), 2),
            "max_losing_streak": best, "current_losing_streak": cur}


def _sd(xs: list[float]) -> float:
    if len(xs) < 2:
        return 1.0
    m = sum(xs) / len(xs)
    v = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(v) or 1.0


def judge(trades: list[dict], tested: dict | None) -> dict:
    """Status + plain explanation for one strategy on one pair from one source."""
    m = metrics(trades)
    n = m["trades"]
    why, status = [], "healthy"
    if n < MIN_TRADES:
        return {"status": "too_early", "status_text": STATUS_TEXT["too_early"], "metrics": m,
                "summary": (f"Only {n} closed trade{'s' if n != 1 else ''} so far. That's far too few to tell if it works; "
                            f"one lucky or unlucky trade changes everything. I'll judge it after at least {MIN_TRADES}."),
                "reasons": [], "recommendation": None}
    recent = [float(t["r"] or 0) for t in trades[-RECENT:]]
    k = len(recent)
    mean = sum(recent) / k
    exp = tested.get("expectancy_r") if tested else None
    win = tested.get("win_rate") if tested else None
    if exp is not None:
        z = (mean - exp) / (_sd(recent) / math.sqrt(k))
        if z <= -2:
            status = "needs_review"
            why.append(f"Its last {k} trades averaged {mean:+.2f}R, but in the Lab test it averaged {exp:+.2f}R. "
                       "That gap is bigger than bad luck usually explains.")
        elif z <= -1.5:
            status = "watch"
            why.append(f"Its last {k} trades averaged {mean:+.2f}R, lower than the {exp:+.2f}R it made in the Lab test. "
                       "It could still be bad luck.")
    if win is not None and m["current_losing_streak"] > 0:
        p_loss = max(0.01, min(0.99, 1 - win / 100))
        p = p_loss ** m["current_losing_streak"]
        if p < 0.005:
            status = "needs_review"
            why.append(f"It has lost {m['current_losing_streak']} trades in a row. At its tested win rate of {win:g}%, "
                       "that would happen less than once in 200 tries.")
        elif p < 0.02 and status == "healthy":
            status = "watch"
            why.append(f"It has lost {m['current_losing_streak']} trades in a row, which is unusual for a {win:g}% win rate.")
    if n >= 30 and m["avg_r"] < 0 and (m["profit_factor"] or 0) < 1:
        status = "needs_review"
        why.append(f"Over {n} trades it has lost money overall: it wins some trades, but loses more than it makes.")
    if tested is None and status == "healthy":
        status = "no_test"
    summary = {
        "healthy": f"After {n} trades it's behaving roughly like its Lab test. That's encouraging, not proof.",
        "watch": "It's doing a bit worse than its Lab test. Not a reason to panic, but keep an eye on it.",
        "needs_review": "It's behaving differently from its Lab test. That doesn't mean it's broken for good, but it deserves a look.",
        "no_test": f"{n} trades so far, but there's no Lab test result to compare them with.",
    }[status]
    rec = ("I suggest pausing new trades on this strategy (switch it off on the Trading page) until you've looked into it. "
           "I won't change it or its risk myself." if status == "needs_review" else None)
    return {"status": status, "status_text": STATUS_TEXT[status], "metrics": m, "summary": summary,
            "reasons": why, "recommendation": rec}


def _trade_dict(p: Position, cond: str | None) -> dict:
    return {"id": p.id, "r": p.r, "pnl_usd": p.pnl_usd, "cost_usd": p.cost_usd, "closed_at": p.closed_at,
            "condition": cond}


def by_condition(trades: list[dict]) -> list[dict]:
    """How the strategy did in each market condition (label recorded when the trade was opened)."""
    groups: dict[str, list[dict]] = {}
    for t in trades:
        groups.setdefault(t.get("condition") or "unknown", []).append(t)
    out = []
    for cond, ts in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        m = metrics(ts)
        out.append({"condition": cond, "trades": m["trades"], "win_rate": m["win_rate"], "avg_r": m["avg_r"],
                    "enough": m["trades"] >= MIN_TRADES,
                    "note": None if m["trades"] >= MIN_TRADES else "Not enough trades in this condition to say anything yet."})
    return out


def report(db: Session) -> dict:
    """Every strategy/pair the user has run, per source, with its Lab test next to it."""
    from app.strategies import registry
    from app.trading.odds import tested_odds
    closed = db.scalars(select(Position).where(Position.status == "closed").order_by(Position.closed_at)).all()
    conds = {}
    ids = [p.id for p in closed]
    if ids:
        for d in db.scalars(select(Decision).where(Decision.position_id.in_(ids))).all():
            conds[d.position_id] = ((d.proposal or {}).get("market") or {}).get("primary")
    deps = {(d.strategy, d.instrument): d for d in db.scalars(select(StrategyDeployment)).all()}
    groups: dict[tuple, list[dict]] = {}
    for p in closed:
        groups.setdefault((p.strategy, p.instrument, source_of_broker(p.broker)), []).append(_trade_dict(p, conds.get(p.id)))
    for (s, i), d in deps.items():  # running strategies with no closed trade yet still get a row
        if d.enabled and not any(k[0] == s and k[1] == i for k in groups):
            groups[(s, i, "paper")] = []
    names = registry.names(db)
    rows = []
    for (strategy, inst, src), trades in groups.items():
        dep = deps.get((strategy, inst))
        run = db.get(BacktestRun, dep.backtest_run_id) if dep and dep.backtest_run_id else None
        tested = tested_odds(run)
        j = judge(trades, tested)
        rows.append({"strategy": strategy, "strategy_name": names.get(strategy, strategy), "instrument": inst,
                     "pair": pair(inst), "source": src, "source_text": SOURCES[src],
                     "running": bool(dep and dep.enabled), "deployment_id": dep.id if dep else None,
                     **j, "lab": tested and {**tested, "source_text": SOURCES["lab"]},
                     "by_condition": by_condition(trades)})
    order = {"needs_review": 0, "watch": 1, "healthy": 2, "no_test": 3, "too_early": 4}
    rows.sort(key=lambda r: (order[r["status"]], r["strategy"], r["instrument"]))
    return {"strategies": rows,
            "note": ("Lab results are simulations on past prices. Paper, practice and real-money results are shown "
                     "separately and never added together. Nothing here changes your strategies or risk.")}
