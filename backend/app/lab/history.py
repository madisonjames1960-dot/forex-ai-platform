"""Historical candle download and coverage."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import time

from app.db.models import Candle
from app.execution.oanda_broker import BrokerUncertain
from app.market_data import service as market
from app.market_data.instruments import TIMEFRAMES

PAGE = 5000


def coverage(db: Session) -> list[dict]:
    rows = db.execute(
        select(Candle.instrument, Candle.granularity, func.min(Candle.time), func.max(Candle.time), func.count(),
               func.count(Candle.spread))
        .group_by(Candle.instrument, Candle.granularity).order_by(Candle.instrument, Candle.granularity)).all()
    return [{"instrument": r[0], "timeframe": r[1], "first": r[2].isoformat(), "last": r[3].isoformat(),
             "candles": r[4], "with_spread": r[5]} for r in rows]


PAUSE_BETWEEN_PAGES = 1.0  # seconds, for a broker's own feed (Exness limits requests)
RATE_WAIT = 61  # seconds to wait when the broker says slow down (Exness pauses 60 s)


def sync(ctx, db: Session, instruments: list[str], timeframe: str, years: float) -> dict:
    """Download history for each pair, resuming from what is already stored."""
    market.get_adapter()  # the platform's data account must be set up
    end = datetime.now(timezone.utc)
    want_start = end - timedelta(days=365 * years)
    total = len(instruments)
    partial = ctx.partial if hasattr(ctx, "partial") and isinstance(ctx.partial, dict) else {}
    summary = dict(partial.get("saved", {}))
    cursors = dict(partial.get("cursor", {}))  # where this job got to, per instrument (exact resume point)
    for n, inst in enumerate(instruments):
        adapter = market.adapter_for(db, inst)  # the user's own broker for what only it offers
        page = getattr(adapter, "page_size", PAGE)
        first, last, count, with_spread = db.execute(
            select(func.min(Candle.time), func.max(Candle.time), func.count(), func.count(Candle.spread))
            .where(Candle.instrument == inst, Candle.granularity == timeframe)).one()
        if inst in cursors:
            start = datetime.fromisoformat(cursors[inst])  # this job already got this far
        else:
            # Trust stored history only if it reaches back far enough, has spreads and has no big holes
            # (the market is open about 5 days in 7); otherwise download the whole period again.
            expected = (last - first) / TIMEFRAMES[timeframe] * 5 / 7 if first and last else 0
            dense = bool(expected) and count >= 0.8 * expected
            start = last if first and with_spread and dense and first <= want_start + timedelta(days=7) else want_start
        include_first, cursor, saved = True, start, int(summary.get(inst, 0))
        broker_feed = hasattr(adapter, "feed_key")
        while cursor < end:
            try:
                bars = adapter.get_candles_page(inst, timeframe, cursor, page, include_first)
            except BrokerUncertain:
                # the broker asked us to slow down: keep what is saved and carry on after its pause
                if not hasattr(ctx, "checkpoint"):
                    raise
                summary[inst], cursors[inst] = saved, cursor.isoformat()
                ctx.progress((n + min((cursor - want_start) / (end - want_start), 1.0)) / total,
                             f"{inst.replace('_', '/')}: {saved} candles saved; the broker asked for a pause, continuing shortly")
                ctx.checkpoint({"saved": summary, "cursor": cursors}, min_seconds=0)
                if ctx.time_left() < RATE_WAIT + 30:  # a time-sliced job: pause now, the next slice resumes here
                    from app.jobs.queue import JobYield
                    raise JobYield()
                time.sleep(RATE_WAIT)  # plenty of time left in this slice: wait out the broker's pause
                continue
            if broker_feed:
                time.sleep(PAUSE_BETWEEN_PAGES)  # a broker's own feed has a request limit
            bars = [b for b in bars if b.complete]
            if not bars:
                break
            market.store_bars(db, inst, timeframe, bars, getattr(adapter, "name", "broker")[:20])
            saved += len(bars)
            if bars[-1].time <= cursor:
                break
            cursor, include_first = bars[-1].time, False
            done = (cursor - want_start) / (end - want_start)
            ctx.progress((n + min(done, 1.0)) / total, f"{inst.replace('_', '/')}: {saved} candles saved")
            if len(bars) < page - 1 and not hasattr(adapter, "feed_key"):
                break
            if hasattr(ctx, "checkpoint"):  # serverless: pause between pages if the slice is nearly over
                summary[inst], cursors[inst] = saved, cursor.isoformat()
                ctx.checkpoint({"saved": summary, "cursor": cursors}, min_seconds=15)
        summary[inst] = saved
        cursors[inst] = end.isoformat()  # finished: a later slice of this job skips it
        ctx.progress((n + 1) / total, f"{inst.replace('_', '/')} done")
    return {"saved": summary, "timeframe": timeframe, "years": years}


def load_frame(db: Session, instrument: str, timeframe: str, start: datetime | None = None, end: datetime | None = None):
    import pandas as pd
    q = select(Candle.time, Candle.open, Candle.high, Candle.low, Candle.close, Candle.spread).where(
        Candle.instrument == instrument, Candle.granularity == timeframe, Candle.complete.is_(True))
    if start:
        q = q.where(Candle.time >= start)
    if end:
        q = q.where(Candle.time < end)
    rows = db.execute(q.order_by(Candle.time)).all()
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "spread"])
    if df.empty:
        return df
    df = df.set_index(pd.DatetimeIndex(pd.to_datetime(df["time"], utc=True))).drop(columns="time")
    for c in ("open", "high", "low", "close", "spread"):
        df[c] = df[c].astype(float)
    return df
