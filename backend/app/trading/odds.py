"""A signal's tested odds: how its strategy did on the pair in the Lab, on prices it never saw while being tuned.

These are the honest numbers behind every signal. They come only from the out-of-sample part of the Lab test that
allowed the strategy to trade, never from in-sample results and never from a guess.
"""


def tested_odds(run) -> dict | None:
    """Out-of-sample results of one Lab run, or None if the run has no out-of-sample trades."""
    if run is None:
        return None
    summary = run.summary or {}
    oos = summary.get("out_of_sample") or {}
    if not oos.get("trades"):
        return None
    return {
        "run_id": run.id,
        "verdict": run.verdict,
        "trades": oos["trades"],
        "win_rate": oos.get("win_rate"),
        "expectancy_r": oos.get("expectancy_r"),
        "profit_factor": oos.get("profit_factor"),
        "avg_win_r": oos.get("avg_win_r"),
        "avg_loss_r": oos.get("avg_loss_r"),
        "max_drawdown_pct": oos.get("max_drawdown_pct"),
        "from": summary.get("split_time"),
        "to": run.period_end.isoformat() if run.period_end else None,
    }


def odds_text(o: dict | None) -> str:
    """One plain sentence for alerts and the journal."""
    if not o or o.get("win_rate") is None:
        return ""
    exp = o.get("expectancy_r")
    avg = "" if exp is None else f", average {exp:+.2f}R per trade"
    return f"Tested on unseen prices: won {o['win_rate']:g}% of {o['trades']} trades{avg}."
