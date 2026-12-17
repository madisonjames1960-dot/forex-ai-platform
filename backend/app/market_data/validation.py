"""Data quality checks. Trading logic (later phases) must refuse data that fails these checks."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.market_data.base import Bar, Quote

NY = ZoneInfo("America/New_York")


def fx_market_open(ts: datetime) -> bool:
    """Spot FX trades from Sunday 17:00 to Friday 17:00 New York time."""
    ny = ts.astimezone(NY)
    wd, hour = ny.weekday(), ny.hour  # Mon=0 .. Sun=6
    if wd == 5:  # Saturday
        return False
    if wd == 4 and hour >= 17:  # Friday after close
        return False
    if wd == 6 and hour < 17:  # Sunday before open
        return False
    return True


def _closed_between(a: datetime, b: datetime) -> bool:
    """True if the market was closed at some point between two candle times (weekend gap)."""
    step = timedelta(minutes=30)
    t = a + step
    while t < b:
        if not fx_market_open(t):
            return True
        t += step
    return False


@dataclass
class QualityReport:
    total: int = 0
    duplicates_removed: int = 0
    bad_bars_removed: int = 0
    gaps: list[str] = field(default_factory=list)
    out_of_order_fixed: bool = False
    last_bar_complete: bool = True

    @property
    def ok(self) -> bool:
        return self.bad_bars_removed == 0 and not self.gaps

    def as_dict(self) -> dict:
        return {"ok": self.ok, "total": self.total, "duplicates_removed": self.duplicates_removed,
                "bad_bars_removed": self.bad_bars_removed, "gaps": self.gaps[:20], "gap_count": len(self.gaps),
                "out_of_order_fixed": self.out_of_order_fixed, "last_bar_complete": self.last_bar_complete}


def validate_bars(bars: list[Bar], interval: timedelta) -> tuple[list[Bar], QualityReport]:
    rep = QualityReport()
    times = [b.time for b in bars]
    if times != sorted(times):
        rep.out_of_order_fixed = True
    seen: dict[datetime, Bar] = {}
    for b in sorted(bars, key=lambda x: x.time):
        if b.time in seen:
            rep.duplicates_removed += 1
            continue
        sane = (min(b.open, b.high, b.low, b.close) > 0 and b.high >= max(b.open, b.close)
                and b.low <= min(b.open, b.close) and b.high >= b.low)
        if not sane:
            rep.bad_bars_removed += 1
            continue
        seen[b.time] = b
    clean = list(seen.values())

    # Daily candles skip weekends; intraday quiet periods can legitimately have no ticks on M5,
    # so only H1 and above are checked strictly for gaps.
    if interval >= timedelta(hours=1):
        for prev, cur in zip(clean, clean[1:]):
            if cur.time - prev.time > interval and not _closed_between(prev.time, cur.time):
                rep.gaps.append(f"{prev.time.isoformat()} -> {cur.time.isoformat()}")

    rep.total = len(clean)
    rep.last_bar_complete = clean[-1].complete if clean else True
    return clean, rep


def quote_status(q: Quote, now: datetime, stale_seconds: int) -> dict:
    age = (now - q.time).total_seconds()
    market_open = fx_market_open(now)
    return {
        "age_seconds": round(age, 1),
        "market_open": market_open,
        # Outside market hours old prices are expected; inside, they are a warning sign.
        "stale": market_open and age > stale_seconds,
        "valid": q.ask >= q.bid > 0,
    }
