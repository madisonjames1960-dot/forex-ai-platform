"""Research report: findings are computed by code from paper results and Lab results.
The AI (if connected) only rewrites them in plain English; it cannot add numbers.
Suggestions never change anything: a new strategy version must pass the Strategy Lab again.
"""
import json

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.intel.style import MENTOR_STYLE
from app.backtest.metrics import session_of
from app.db.models import BacktestRun, Decision, Position, ResearchReport, StrategyDeployment
from app.strategies import registry

MIN_GROUP = 8


def _name(key, db):
    return registry.name_of(db, key)


def findings(db: Session) -> list[dict]:
    out = []
    closed = db.scalars(select(Position).where(Position.status == "closed")).all()
    n = len(closed)
    if n < 30:
        out.append({"type": "info", "title": "Not enough paper trades yet",
                    "detail": f"{n} closed trades so far. Results under 30 trades mostly show luck. Keep paper trading."})

    # 1) paper results vs Lab expectation, per deployment
    for dep in db.scalars(select(StrategyDeployment)).all():
        ps = [p for p in closed if p.strategy == dep.strategy and p.instrument == dep.instrument]
        run = db.get(BacktestRun, dep.backtest_run_id) if dep.backtest_run_id else None
        if not run or len(ps) < MIN_GROUP:
            continue
        lab = run.summary.get("out_of_sample", {}).get("expectancy_r")
        paper = float(np.mean([float(p.r) for p in ps]))
        if lab is not None and paper < lab - 0.3:
            out.append({"type": "warning", "title": f"{_name(dep.strategy, db)} on {dep.instrument.replace('_', '/')} is below its Lab result",
                        "detail": f"Paper average {paper:+.2f}R over {len(ps)} trades vs Lab unseen-data {lab:+.2f}R. "
                                  "Live conditions may differ from history (costs, regime). Consider switching it off and re-testing.",
                        "data": {"paper_r": round(paper, 3), "lab_r": lab, "trades": len(ps)}})

    # 2) weak sessions / pairs per strategy
    groups: dict = {}
    for p in closed:
        groups.setdefault((p.strategy, "session", session_of(p.opened_at.hour)), []).append(float(p.r))
        groups.setdefault((p.strategy, "pair", p.instrument.replace("_", "/")), []).append(float(p.r))
    for (strat, kind, key), rs in sorted(groups.items()):
        if len(rs) >= MIN_GROUP and np.mean(rs) < -0.1:
            out.append({"type": "suggestion", "title": f"{_name(strat, db)} is weak in {key}",
                        "detail": f"Average {np.mean(rs):+.2f}R over {len(rs)} trades ({kind}). Consider testing a version "
                                  f"that avoids {key} in the Strategy Lab before changing anything.",
                        "data": {"strategy": strat, kind: key, "trades": len(rs), "avg_r": round(float(np.mean(rs)), 3)}})

    # 3) costs
    if n >= MIN_GROUP:
        costs = sum(float(p.cost_usd) for p in closed)
        gross_win = sum(float(p.pnl_usd) for p in closed if float(p.pnl_usd) > 0)
        if gross_win > 0 and costs / gross_win > 0.3:
            out.append({"type": "warning", "title": "Trading costs are eating profits",
                        "detail": f"Spread and slippage cost ${costs:,.2f}, which is {costs / gross_win:.0%} of gross wins.",
                        "data": {"costs": round(costs, 2), "gross_wins": round(gross_win, 2)}})

    # 4) what blocks trades most
    rej = db.scalars(select(Decision).where(Decision.outcome != "approved").order_by(Decision.id.desc()).limit(300)).all()
    blocks: dict = {}
    for d in rej:
        for c in d.checks:
            if not c["passed"]:
                blocks[c["name"]] = blocks.get(c["name"], 0) + 1
        if d.outcome in ("ai_rejected", "ai_wait"):
            blocks["AI review"] = blocks.get("AI review", 0) + 1
    if blocks:
        top = sorted(blocks.items(), key=lambda kv: -kv[1])[:3]
        out.append({"type": "info", "title": "What stops trades most often",
                    "detail": ", ".join(f"{k} ({v})" for k, v in top) + ". This is the system staying out of poor conditions, "
                              "not necessarily a problem.", "data": dict(top)})
    if not out:
        out.append({"type": "info", "title": "Nothing notable yet", "detail": "No clear weaknesses found in the data so far."})
    return out


SUMMARY_SYSTEM = MENTOR_STYLE + """

TASK: Write a short research note for the platform owner from the findings given.
Use ONLY the findings given. Do not add numbers, facts or predictions. Under 150 words. Start with the single most
important point. End with: "Any change must be tested in the Strategy Lab first." """


def generate(db: Session, user_email: str) -> ResearchReport:
    f = findings(db)
    summary = None
    if llm.configured():
        try:
            resp = llm.call(db, SUMMARY_SYSTEM, [{"role": "user", "parts": [{"text": json.dumps(f)}]}])
            summary = resp.text.strip() or None
        except llm.LLMError as e:
            summary = f"(AI summary unavailable: {e})"
    rep = ResearchReport(findings=f, summary=summary, created_by=user_email)
    db.add(rep)
    db.commit()
    return rep
