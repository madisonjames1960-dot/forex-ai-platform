"""Job handlers for the Strategy Lab.

Both jobs are resumable: progress is saved after each step (ctx.checkpoint), so on a serverless host a job
can pause when its time slice ends and continue in the next slice without redoing finished work.
"""
from datetime import datetime, timedelta, timezone

from app.backtest.engine import AccountSettings, Costs
from app.backtest.validation import validate
from app.db.models import BacktestRun
from app.jobs.worker import handler
from app.lab import history
from app.strategies import registry

MIN_BARS = 2000
STEP_SECONDS = 60  # do not start a strategy x pair test with less than this left in the slice


@handler("history_sync")
def history_sync(ctx):
    p = ctx.params
    return history.sync(ctx, ctx.db, p["instruments"], p["timeframe"], float(p["years"]))


@handler("backtest")
def backtest(ctx):
    p = ctx.params
    db = ctx.db
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=365 * float(p["years"]))
    costs = Costs(slippage_pips=float(p["slippage_pips"]), commission_per_100k=float(p["commission_per_100k"]),
                  commission_per_lot=float(p.get("commission_per_lot", 0.0)),
                  spread_multiplier=float(p.get("spread_multiplier", 1.0)))
    acct = AccountSettings(risk_pct=float(p["risk_pct"]))
    pairs, strategies = p["instruments"], p["strategies"]
    total = len(pairs) * len(strategies)
    state = {"runs": list(ctx.partial.get("runs", [])), "notes": list(ctx.partial.get("notes", [])),
             "done": list(ctx.partial.get("done", []))}
    did_one = False  # always finish at least one test per slice, so short slices still make progress
    for inst in pairs:
        todo = [k for k in strategies if f"{inst}:{k}" not in state["done"]]
        if not todo:
            continue
        frames: dict = {}  # each strategy is tested on its own timeframe (SLP: 15-minute, the rest: 1-hour)
        for key in todo:
            if did_one and ctx.time_left() < STEP_SECONDS:
                ctx.checkpoint(state, min_seconds=STEP_SECONDS)  # pauses the job; next slice resumes here
            s = registry.get(db, key)
            if s is None:  # a learned method that was discarded or edited after the test was queued
                state["notes"].append(f"{key}: no longer approved; skipped.")
                state["done"].append(f"{inst}:{key}")
                ctx.checkpoint(state, min_seconds=0)
                continue
            tf = s.timeframe
            if tf not in frames:
                frames[tf] = history.load_frame(db, inst, tf, start, end)
            df = frames[tf]
            if len(df) < MIN_BARS:
                tf_name = {"H1": "1-hour", "M15": "15-minute"}.get(tf, tf)
                state["notes"].append(f"{s.name} on {inst.replace('_', '/')}: only {len(df)} {tf_name} candles stored; "
                                      f"download {tf_name} history first (need {MIN_BARS}).")
                state["done"].append(f"{inst}:{key}")
                ctx.checkpoint(state, min_seconds=0)
                continue
            label = f"{s.name} on {inst.replace('_', '/')}"
            done_n = len(state["done"])

            def prog(f, msg, d=done_n):
                ctx.progress((d + f) / total, f"{label}: {msg}")

            out = validate(df, s, inst, costs, acct, prog)
            run = BacktestRun(job_id=ctx.job_id, strategy=key, version=s.version, instrument=inst, timeframe=tf,
                              period_start=df.index[0].to_pydatetime(), period_end=df.index[-1].to_pydatetime(),
                              params=out["chosen_params"], costs=p, verdict=out["verdict"], summary=out)
            db.add(run)
            db.commit()
            state["runs"].append({"run_id": run.id, "strategy": key, "strategy_name": s.name, "instrument": inst,
                                  "verdict": out["verdict"], "oos_trades": out["out_of_sample"]["trades"],
                                  "oos_expectancy_r": out["out_of_sample"]["expectancy_r"],
                                  "oos_profit_factor": out["out_of_sample"]["profit_factor"],
                                  "wf_expectancy_r": out["walk_forward"]["expectancy_r"]})
            state["done"].append(f"{inst}:{key}")
            ctx.progress(len(state["done"]) / total, f"{label}: {out['verdict']}")
            did_one = True
            ctx.checkpoint(state, min_seconds=0)  # save; never lose a finished test
    order = {"promising": 0, "weak": 1, "insufficient_trades": 2, "rejected": 3}
    runs = sorted(state["runs"], key=lambda r: (order[r["verdict"]], -(r["oos_expectancy_r"] or -99)))
    return {"runs": runs, "notes": state["notes"], "label": "Historical simulation - not a guarantee of future results"}
