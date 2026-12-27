"""Historical candle download and coverage."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import threading
import time
from collections import OrderedDict

from app.db.models import Candle
from app.execution.oanda_broker import BrokerUncertain
from app.market_data import service as market
from app.market_data.instruments import TIMEFRAMES

PAGE = 5000


# The coverage table counts every stored candle, which is heavy work for the database. The Lab page asks for it
# often, so the answer is kept for a few minutes and cleared when a download saves new history.
COVERAGE_SECONDS = 600
_coverage: dict = {"at": 0.0, "rows": None}
# The last few histories the Lab tested, kept in memory. A repeat test reads only the newest candles from the
# database instead of all 5 years again (one 5-year 15-minute history is about 12 MB of database traffic).
FRAME_SLOTS = 3
FRAME_MAX_ROWS = 400_000  # never keep a history bigger than this in memory
REFRESH_DAYS = 30  # re-read this many recent days on every use, so newly completed candles are included
_frames: "OrderedDict[tuple[str, str], tuple[datetime | None, object]]" = OrderedDict()
_lock = threading.Lock()


def forget(instrument: str | None = None, timeframe: str | None = None) -> None:
    """New history was saved: drop what is kept in memory for it."""
    with _lock:
        _coverage["rows"] = None
        for key in list(_frames):
            if (instrument is None or key[0] == instrument) and (timeframe is None or key[1] == timeframe):
                del _frames[key]


def coverage(db: Session) -> list[dict]:
    with _lock:
        if _coverage["rows"] is not None and time.monotonic() - _coverage["at"] < COVERAGE_SECONDS:
            return _coverage["rows"]
    out = _coverage_query(db)
    with _lock:
        _coverage.update(at=time.monotonic(), rows=out)
    return out


def _coverage_query(db: Session) -> list[dict]:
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
        forget(inst, timeframe)
        ctx.progress((n + 1) / total, f"{inst.replace('_', '/')} done")
    return {"saved": summary, "timeframe": timeframe, "years": years}


def load_frame(db: Session, instrument: str, timeframe: str, start: datetime | None = None, end: datetime | None = None):
    """Complete candles in [start, end), as floats. Uses the copy kept in memory when it covers the period."""
    import pandas as pd
    key = (instrument, timeframe)
    with _lock:
        hit = _frames.get(key)
        if hit is not None:
            _frames.move_to_end(key)
    df = None
    if hit is not None:
        kept_from, kept = hit
        if not kept.empty and (kept_from is None or (start is not None and start >= kept_from)):
            since = kept.index[-1].to_pydatetime() - timedelta(days=REFRESH_DAYS)
            fresh = _query_frame(db, instrument, timeframe, since, None)
            df = pd.concat([kept[kept.index < pd.Timestamp(since)], fresh])
            kept_from_new = kept_from
    if df is None:
        df = _query_frame(db, instrument, timeframe, start, None)
        kept_from_new = start
    if not df.empty and len(df) <= FRAME_MAX_ROWS:
        with _lock:
            _frames[key] = (kept_from_new, df)
            _frames.move_to_end(key)
            while len(_frames) > FRAME_SLOTS:
                _frames.popitem(last=False)
    if df.empty:
        return df
    if start is not None:
        df = df[df.index >= pd.Timestamp(start)]
    if end is not None:
        df = df[df.index < pd.Timestamp(end)]
    return df.copy()  # callers may change their copy; the one kept in memory stays as stored


def _query_frame(db: Session, instrument: str, timeframe: str, start: datetime | None, end: datetime | None):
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
