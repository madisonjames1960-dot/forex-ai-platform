from datetime import datetime, timedelta, timezone

from app.market_data.base import Bar, Quote
from app.market_data.sessions import session_status
from app.market_data.validation import fx_market_open, quote_status, validate_bars

H1 = timedelta(hours=1)


def bar(t, o=1.1, h=1.2, l=1.0, c=1.15, complete=True):
    return Bar(time=t, open=o, high=h, low=l, close=c, volume=10, complete=complete)


def test_market_hours():
    # Wed 17 Dec 2026 12:00 UTC -> open
    assert fx_market_open(datetime(2026, 12, 16, 12, tzinfo=timezone.utc))
    # Saturday -> closed
    assert not fx_market_open(datetime(2026, 12, 19, 12, tzinfo=timezone.utc))
    # Friday 18 Dec 2026 22:30 UTC = 17:30 New York -> closed
    assert not fx_market_open(datetime(2026, 12, 18, 22, 30, tzinfo=timezone.utc))
    # Sunday 20 Dec 2026 22:30 UTC = 17:30 New York -> open
    assert fx_market_open(datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc))


def test_duplicates_and_bad_bars_removed():
    t0 = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
    bars = [bar(t0), bar(t0), bar(t0 + H1, h=1.0, l=1.2), bar(t0 + 2 * H1)]
    clean, rep = validate_bars(bars, H1)
    assert rep.duplicates_removed == 1 and rep.bad_bars_removed == 1
    assert len(clean) == 2
    assert len(rep.gaps) == 1  # removing the bad bar leaves a real hole, and it is reported
    clean, rep = validate_bars([bar(t0), bar(t0 + 3 * H1)], H1)
    assert len(rep.gaps) == 1 and not rep.ok


def test_weekend_is_not_a_gap():
    fri = datetime(2026, 12, 18, 21, tzinfo=timezone.utc)  # last hour before close
    sun = datetime(2026, 12, 20, 22, tzinfo=timezone.utc)  # first hour after open
    clean, rep = validate_bars([bar(fri), bar(sun)], H1)
    assert rep.gaps == [] and rep.ok


def test_out_of_order_sorted():
    t0 = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
    clean, rep = validate_bars([bar(t0 + H1), bar(t0)], H1)
    assert rep.out_of_order_fixed and clean[0].time == t0


def test_stale_quote_flagged_only_when_market_open():
    now = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    q = Quote("EUR_USD", now - timedelta(seconds=120), 1.1, 1.1001, True)
    assert quote_status(q, now, 30)["stale"] is True
    sat = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    assert quote_status(Quote("EUR_USD", sat - timedelta(hours=10), 1.1, 1.1001, False), sat, 30)["stale"] is False


def test_sessions_london_active_midday():
    s = session_status(datetime(2026, 12, 16, 14, tzinfo=timezone.utc))  # 14:00 London, 09:00 New York
    active = {x["name"] for x in s["sessions"] if x["active"]}
    assert "London" in active and "New York" in active and "Tokyo (Asian)" not in active
    weekend = session_status(datetime(2026, 12, 19, 12, tzinfo=timezone.utc))
    assert not any(x["active"] for x in weekend["sessions"])
