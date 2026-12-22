"""Opportunity watchlist: every strategy on every watched instrument, refreshed about every 15 minutes.

For each (strategy, instrument) it records which of the strategy's own entry rules are met and which are still
pending, the market around it (trend / range / breakout, volatility, nearest support and resistance, higher
timeframes), and what would make the idea wrong. Detection only: nothing here places or proposes a trade.
A setup whose rules are all met also gets a full trade check (the same risk engine the bot uses), so the
reason it would or would not be traded is visible. Switched-on strategies keep trading through the normal cycle.

score = share of the strategy's entry rules that are met (0-100). It is not a chance of winning.
"""
import logging
import time
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.indicators import bars_to_frame
from app.db.models import Opportunity, StrategyDeployment
from app.market_data import service as market
from app.market_data.instruments import CATALOGUE, TIMEFRAMES
from app.strategies import registry
from app.trading import state as st

log = logging.getLogger(__name__)

SCAN_EVERY = 4 * 60    # seconds between scans for one user; each scan takes the instruments seen longest ago first
AUTO = True           # the trading cycle runs the scan (tests switch this off unless they test it)
SCAN_BUDGET = 40       # seconds one scan may use; what is left over waits for the next scan


def bars_needed(strat) -> int:
    return min(max(300, strat.warmup + 100), 5000)


def watched(db: Session) -> list[str]:
    """Every instrument there are prices for: switched-on ones first, then the user's list, then all the others the
    platform's data account or the user's own broker price. Watching is not permission: whether a trade may be taken
    is still decided by the strategy's switch, the instrument list and every risk check."""
    deployed = [d.instrument for d in db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True)))]
    listed = list(st.risk_settings(db).enabled_instruments or [])
    others = list(market.priced_instruments())
    try:
        others += list(market.broker_feed(db)[1])
    except Exception:
        db.rollback()
    out = []
    for i in deployed + listed + others:
        if i in CATALOGUE and i not in out:
            out.append(i)
    return out


def scan_order(db: Session, instruments: list[str]) -> list[str]:
    """Instruments never scanned first, then the ones looked at longest ago."""
    from sqlalchemy import func
    seen = dict(db.execute(select(Opportunity.instrument, func.min(Opportunity.updated_at))
                           .group_by(Opportunity.instrument)).all())
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return sorted(instruments, key=lambda i: (seen.get(i) or epoch, instruments.index(i)))


# What each stage means. score is rule completion only; a stage is never a chance of winning.
STAGES = {
    "candidate": "Validated trade candidate: every entry rule is met and every risk check passes.",
    "rejected": "Rejected opportunity: every entry rule is met, but a risk check failed.",
    "almost": "Entry conditions almost complete: one rule is still missing.",
    "developing": "Developing opportunity: some rules are met; not a trade.",
    "invalidated": "Invalidated setup: it was developing, but its main rule no longer holds.",
    "none": "No setup: none of the rules are met.",
    "no_data": "No usable prices, so nothing is judged.",
}
# Checks about permission or switches rather than the market: they say whether YOU may trade it here, not whether
# the setup itself is sound. Watching is separate from trading permission.
PERMISSION_CHECKS = {"Strategy switched on", "Instrument switched on", "Mode", "New trades", "Demo record"}


def stage_of(assessed: dict, check: dict | None, note: str, old: Opportunity | None) -> tuple[str, str]:
    if note:
        return "no_data", note
    if old is not None and old.stage in ("developing", "almost", "candidate", "rejected") and old.direction \
            and not (assessed.get("premise") or {}).get(old.direction, True):
        rule = (assessed.get("first_rule") or {}).get(old.direction) or "its main rule"
        return "invalidated", f"Was a {old.direction} setup ({old.stage}); invalidated: \"{rule}\" no longer holds."
    if assessed["ready"]:
        if check is None:
            return "rejected", "All entry rules are met, but the trade could not be checked (no account to check against)."
        market_fail = [f for f in check["failed"] if f["name"] not in PERMISSION_CHECKS]
        perm_fail = [f for f in check["failed"] if f["name"] in PERMISSION_CHECKS]
        if market_fail:
            return "rejected", "Risk check failed: " + "; ".join(f["detail"] for f in market_fail[:3])
        extra = (" Not tradable for you right now: " + "; ".join(f["detail"] for f in perm_fail[:3])) if perm_fail else \
            " It would go to you for Approve or Reject."
        return "candidate", "Every entry rule and every risk check passes." + extra
    if assessed["met"] == 0:
        return "none", "No rules met."
    if assessed["total"] >= 2 and assessed["total"] - assessed["met"] == 1:
        return "almost", f"One rule missing: {assessed['waiting'][0]}." if assessed.get("waiting") else "One rule missing."
    return "developing", f"{assessed['met']} of {assessed['total']} rules met."


def market_context(df, instrument: str) -> dict:
    """Plain facts about the market on this timeframe: what kind of market, volatility, nearby levels."""
    from app.analysis.service import analyse_frame
    a = analyse_frame(df, instrument)
    if not a.get("ok"):
        return {"label": "Not enough data", "detail": a.get("reason", "")}
    reg, vol = a["regime"], a["volatility"]
    close = float(df["close"].iloc[-1])
    prior = df.iloc[-21:-1]
    if len(prior) == 20 and close > float(prior["high"].max()):
        label = "Breaking out above the 20-candle range"
    elif len(prior) == 20 and close < float(prior["low"].min()):
        label = "Breaking out below the 20-candle range"
    elif reg.get("regime") == "trending":
        label = f"Trending {reg.get('direction') or ''}".strip()
    elif reg.get("regime") == "ranging":
        label = "Ranging"
    else:
        label = "Unclear (between trend and range)"
    return {"label": label, "adx": reg.get("adx"), "bias": a["bias"],
            "volatility": vol.get("state"), "volatility_pct": vol.get("percentile"),
            "support": (a.get("support") or {}).get("mid"), "resistance": (a.get("resistance") or {}).get("mid"),
            "structure": (a.get("structure") or {}).get("trend")}


def higher_timeframes(db: Session, instrument: str) -> dict:
    """Daily / 4-hour / 1-hour bias from the platform's analysis (cached there)."""
    try:
        from app.analysis.service import analyse_instrument
        r = analyse_instrument(db, instrument)
        return {"alignment": r["alignment"],
                "bias": {tf: (v.get("bias") if v.get("ok") else None) for tf, v in r["timeframes"].items()}}
    except Exception as e:  # context only: never stop the scan
        db.rollback()
        return {"alignment": "unknown", "error": str(e)[:120]}


def frame_for(db: Session, instrument: str, tf: str, count: int, now: datetime, cache: dict):
    """(complete-candle frame, None) or (None, note saying why there is nothing to judge)."""
    key = (instrument, tf, count)
    if key in cache:
        return cache[key]
    try:
        res = market.get_candles(db, instrument, tf, count, store_last=50)
    except Exception as e:
        db.rollback()
        out = (None, f"No prices right now ({str(e)[:120]}). Nothing can be judged; no trading on it.")
    else:
        if not res["live"]:
            out = (None, "Market data is not live (only stored candles). No trading on it until live prices return.")
        else:
            df = bars_to_frame(res["candles"])
            df = df[df["complete"]] if not df.empty else df
            if df.empty:
                out = (None, "No finished candles yet.")
            elif now - df.index[-1].to_pydatetime() > TIMEFRAMES[tf] * 3 + timedelta(minutes=5):
                out = (df, "No fresh candle: the market is closed or paused, so this is the last known state.")
            else:
                out = (df, "")
    cache[key] = out
    return out


def upsert(db: Session, strategy: str, instrument: str, tf: str, now: datetime, **vals) -> Opportunity:
    row = current(db, strategy, instrument)
    if row is None:
        row = Opportunity(strategy=strategy, instrument=instrument, timeframe=tf, updated_at=now)
        db.add(row)
    row.timeframe, row.updated_at = tf, now
    for k, v in vals.items():
        setattr(row, k, v)
    return row


def current(db: Session, strategy: str, instrument: str) -> Opportunity | None:
    return db.scalar(select(Opportunity).where(Opportunity.strategy == strategy, Opportunity.instrument == instrument))


def record(db: Session, strat, params: dict, instrument: str, df, now: datetime, note: str = "", market_ctx=None,
           check=None, assessed: dict | None = None) -> dict:
    """Assess the newest finished candle and store it with its stage. Returns the assessment."""
    if assessed is None:
        a = strat.prepare(df, params)
        assessed = strat.assess(len(df) - 1, a, params)
    old = current(db, strat.key, instrument)
    if old is not None and old.bar_time is not None and old.bar_time == df.index[-1].to_pydatetime() \
            and old.stage == "invalidated":
        stage, stage_note = old.stage, old.stage_note  # same candle seen again: keep what was found
    else:
        stage, stage_note = stage_of(assessed, check, note, old)
    vals = dict(direction=assessed["direction"], ready=assessed["ready"], score=assessed["score"],
                met=assessed["met"], total=assessed["total"], summary=assessed["summary"],
                conditions=assessed["conditions"], invalidation=assessed["invalidation"],
                price=float(df["close"].iloc[-1]), bar_time=df.index[-1].to_pydatetime(),
                data_ok=not note, data_note=note, check=check, stage=stage, stage_note=stage_note)
    if market_ctx is not None:
        vals["market"] = market_ctx
    upsert(db, strat.key, instrument, strat.timeframe, now, **vals)
    return assessed


def no_data(db: Session, strat, instrument: str, now: datetime, note: str) -> None:
    upsert(db, strat.key, instrument, strat.timeframe, now, direction=None, ready=False, score=0, met=0, total=0,
           summary=note, conditions=[], data_ok=False, data_note=note, check=None, stage="no_data", stage_note=note)


def trade_check(db, broker, strat, params, instrument, df, quotes, now, summary, ok, bnote) -> dict | None:
    """A ready setup goes through every risk check, exactly as the bot would, but nothing is sent."""
    from app.analysis.indicators import atr as _atr
    from app.trading.cycle import risk_check
    from app.trading.ideas import asking
    a = strat.prepare(df, params)
    sig = strat.signal(len(df) - 1, a, params)
    if sig is None or broker is None:
        return None
    if getattr(strat, "stop_adds_spread", False) and "spread" not in df.columns:
        q = quotes.get(instrument)
        if q and q.get("ask") and q.get("bid"):
            from dataclasses import replace as _rep
            sig = _rep(sig, stop=sig.stop - sig.direction * (q["ask"] - q["bid"]))
    at = _atr(df, 14).iloc[-1]
    at = float(at) if at == at and at > 0 else None
    last = float(df["close"].iloc[-1])
    res, _, _, _ = risk_check(db, broker, instrument, strat.key, sig.direction, sig.stop, sig.target, last, at,
                              quotes, now, summary, ok, bnote, asking(db, now), None, limit_entry=sig.entry)
    rs = st.risk_settings(db)
    return {"approved": res.approved, "direction": "buy" if sig.direction == 1 else "sell",
            "entry": res.entry if res.entry is not None else (sig.entry or last), "limit": sig.entry is not None,
            "stop": sig.stop, "target": sig.target, "units": res.units, "risk_usd": round(res.risk_usd, 2),
            "risk_pct": float(rs.risk_per_trade_pct), "reason": sig.reason,
            "failed": [{"name": c["name"], "detail": c["detail"]} for c in res.failed],
            "passed": len(res.checks) - len(res.failed)}


def scan(db: Session, broker, quotes: dict, now: datetime, summary=None, broker_ok: bool = True, bnote: str = "",
         force: bool = False) -> dict:
    """Refresh the watchlist for the current user, at most every SCAN_EVERY seconds unless forced."""
    from app.core.tenant import current_user_id
    from app.db import lease
    uid = current_user_id(db)
    if not force and not lease.acquire(db.get_bind(), f"scan:{uid}", SCAN_EVERY):
        return {"skipped": "scanned recently"}
    started, done, ready = time.monotonic(), 0, 0
    strategies = registry.all_for_lab(db)
    deps = {(d.strategy, d.instrument): d for d in
            db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True))).all()}
    cache: dict = {}
    for inst in scan_order(db, watched(db)):
        if time.monotonic() - started > SCAN_BUDGET:
            break
        mtf = None
        for strat in strategies:
            if time.monotonic() - started > SCAN_BUDGET:
                break
            dep = deps.get((strat.key, inst))
            params = dep.params if dep and dep.params else strat.default_params
            df, note = frame_for(db, inst, strat.timeframe, bars_needed(strat), now, cache)
            try:
                if df is None or len(df) < strat.warmup + 1:
                    no_data(db, strat, inst, now, note or "Not enough price history yet.")
                    continue
                if mtf is None:
                    mtf = higher_timeframes(db, inst)
                ctx_key = ("ctx", inst, strat.timeframe)
                if ctx_key not in cache:
                    cache[ctx_key] = market_context(df, inst)
                ctx = dict(cache[ctx_key]) | {"timeframes": mtf}
                a = strat.prepare(df, params)
                res = strat.assess(len(df) - 1, a, params)
                check = None
                if res["ready"] and not note:
                    ready += 1
                    check = trade_check(db, broker, strat, params, inst, df, quotes, now, summary, broker_ok, bnote)
                record(db, strat, params, inst, df, now, note, ctx, check, assessed=res)
                done += 1
            except Exception:  # one broken combination must not stop the rest
                db.rollback()
                log.exception("watchlist: %s %s failed", strat.key, inst)
        db.commit()
    return {"assessed": done, "ready": ready, "seconds": round(time.monotonic() - started, 1)}


def as_dict(o: Opportunity, deployed: bool, lab: str | None, names: dict) -> dict:
    return {"id": o.id, "strategy": o.strategy, "strategy_name": names.get(o.strategy, o.strategy),
            "instrument": o.instrument, "pair": o.instrument.replace("_", "/"), "timeframe": o.timeframe,
            "direction": o.direction, "ready": o.ready, "score": o.score, "met": o.met, "total": o.total,
            "summary": o.summary, "conditions": o.conditions or [], "invalidation": o.invalidation,
            "market": o.market or {}, "check": o.check, "price": float(o.price) if o.price is not None else None,
            "data_ok": o.data_ok, "data_note": o.data_note, "switched_on": deployed, "lab_verdict": lab,
            "stage": o.stage, "stage_label": STAGES.get(o.stage, "").split(":")[0], "stage_note": o.stage_note,
            "bar_time": o.bar_time.isoformat() if o.bar_time else None, "updated_at": o.updated_at.isoformat()}


ORDER = ["candidate", "rejected", "almost", "developing", "invalidated", "none", "no_data"]


def listing(db: Session, latest_runs: dict, include_quiet: bool = False) -> tuple[list[dict], dict]:
    """(rows, counts per stage). Most useful first: candidates, rejected, almost complete, developing, invalidated.
    'No setup' and 'no data' rows are only counted unless include_quiet."""
    deps = {(d.strategy, d.instrument) for d in
            db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True))).all()}
    names = registry.names(db)
    counts = {k: 0 for k in ORDER}
    out = []
    for o in db.scalars(select(Opportunity)).all():
        counts[o.stage] = counts.get(o.stage, 0) + 1
        if not include_quiet and o.stage in ("none", "no_data"):
            continue
        run = latest_runs.get((o.strategy, o.instrument))
        out.append(as_dict(o, (o.strategy, o.instrument) in deps, run.verdict if run else None, names))
    rank = {k: n for n, k in enumerate(ORDER)}
    out.sort(key=lambda r: (rank.get(r["stage"], 99), -r["score"], not r["switched_on"], r["pair"], r["strategy"]))
    return out, counts
