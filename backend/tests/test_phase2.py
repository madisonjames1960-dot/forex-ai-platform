"""Calendar budget/parsing, trade conditions, scanner rules and the analysis endpoints."""
from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import pandas as pd
import pytest

from app.analysis import conditions, scanner
from app.analysis.service import analyse_frame, clear_cache
from app.calendar import service as cal
from app.calendar.provider import FinanceCalendarClient, ForexFactoryClient, parse_events, parse_ff
from app.db.session import get_db
from app.market_data import service as market
from app.market_data.adapters.oanda import OandaAdapter

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)  # Wednesday, London + New York open


@pytest.fixture(autouse=True)
def reset():
    clear_cache()
    cal.set_client(None)
    from app.analysis import routes
    routes._scan_cache.clear()
    yield
    cal.set_client(None)


@pytest.fixture
def db():
    gen = get_db()
    session = next(gen)
    yield session
    session.close()


# ---------- calendar ----------

def test_parse_events_strict():
    payload = {"truncated": False, "events": [
        {"id": 1, "title": "CPI", "country": "US", "datetime_utc": "2026-12-16T13:30:00Z", "impact": "high"},
        {"title": "GDP", "country": "GB", "date": "2026-12-17", "time": "07:00", "impact": "High"},
        {"title": "No time", "country": "JP", "impact": "high"},             # skipped: no time
        {"title": "Weird", "country": "US", "datetime_utc": "2026-12-16T10:00:00Z", "impact": "huge"},  # skipped
    ]}
    ev, skipped, trunc = parse_events(payload)
    assert [e.title for e in ev] == ["CPI", "GDP"] and skipped == 2 and not trunc
    assert ev[0].currency == "USD" and ev[1].currency == "GBP" and ev[1].time.hour == 7


def calendar_transport(counter, events=None, status=200):
    def handler(req: httpx.Request):
        counter.append(req.url.params["country"])
        assert req.headers["x-api-key"] == "k" and req.url.params["tz"] == "UTC"
        countries = req.url.params["country"].split(",")
        evs = [e for e in (events or []) if e["country"] in countries]
        return httpx.Response(status, json={"events": evs})
    return httpx.MockTransport(handler)


def test_refresh_budget_and_freshness(db):
    calls = []
    cal.set_client(FinanceCalendarClient("k", transport=calendar_transport(calls, [
        {"id": "a", "title": "NFP", "country": "US", "datetime_utc": (NOW + timedelta(minutes=20)).isoformat(), "impact": "high"},
        {"id": "b", "title": "BoJ", "country": "JP", "datetime_utc": (NOW + timedelta(days=2)).isoformat(), "impact": "high"},
    ])))
    r = cal.refresh(db, NOW)
    assert r["refreshed"] and r["events"] == 2 and len(calls) == 3  # 3 country batches
    assert cal.refresh(db, NOW + timedelta(hours=1))["reason"] == "fresh" and len(calls) == 3
    # Forced refreshes stop at the daily limit (10 calls -> 3 refreshes = 9 calls)
    assert cal.refresh(db, NOW, force=True)["refreshed"]
    assert cal.refresh(db, NOW, force=True)["refreshed"]
    assert cal.refresh(db, NOW, force=True)["reason"] == "budget"
    assert cal.usage(db, NOW)["calls_today"] == 9
    risk = cal.event_risk(db, ["EUR", "USD"], NOW)
    assert risk["known"] and risk["blocking"][0]["title"] == "NFP"
    assert cal.event_risk(db, ["GBP", "JPY"], NOW)["blocking"] == []


def test_refresh_error_recorded(db):
    calls = []
    cal.set_client(FinanceCalendarClient("k", transport=calendar_transport(calls, status=403)))
    r = cal.refresh(db, NOW)
    assert r["reason"] == "error" and "403" in r["message"]
    assert cal.usage(db, NOW)["last_error"]
    # No automatic retry for an hour, so a broken key can't use up the free budget
    assert cal.refresh(db, NOW + timedelta(minutes=10))["reason"] == "backoff"
    assert len(calls) == 1
    assert cal.refresh(db, NOW + timedelta(minutes=61))["reason"] == "error" and len(calls) == 2


def test_calendar_not_configured(client, auth):
    body = client.get("/api/calendar", headers=auth).json()
    assert body["configured"] is False and body["refresh"]["reason"] == "not_configured" and body["events"] == []


def ff_event(title, ccy, date, impact="High"):
    return {"title": title, "country": ccy, "date": date, "impact": impact, "forecast": "", "previous": ""}


def test_parse_forex_factory_feed():
    ev, skipped = parse_ff([
        ff_event("CPI m/m", "CAD", "2026-12-14T08:30:00-05:00"),
        ff_event("Bank Holiday", "JPY", "2026-12-14T00:00:00-05:00", "Holiday"),
        ff_event("OPEC Meeting", "All", "2026-12-14T09:00:00-05:00", "Medium"),  # skipped: not a currency
        ff_event("No zone", "USD", "2026-12-14T09:00:00"),                        # skipped: time zone unknown
        ff_event("Odd", "USD", "2026-12-14T09:00:00-05:00", "Huge"),             # skipped: unknown impact
        "not an event",                                                          # skipped
    ])
    assert [e.title for e in ev] == ["CPI m/m", "Bank Holiday"] and skipped == 4
    assert ev[0].currency == "CAD" and ev[0].impact == "high" and ev[0].time == datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)
    assert ev[1].all_day and ev[1].impact == "low"  # holidays never block trades


def ff_transport(calls, feed, status=200):
    def handler(req: httpx.Request):
        assert req.url.host == "nfs.faireconomy.media" and req.url.path == "/ff_calendar_thisweek.json"
        calls.append(1)
        return httpx.Response(status, json=feed() if callable(feed) else feed)
    return httpx.MockTransport(handler)


def test_forex_factory_refresh_blocks_news_and_replaces_the_week(db):
    calls, feed = [], {"v": [ff_event("FOMC Statement", "USD", "2026-12-16T09:15:00-05:00"),
                             ff_event("German Ifo", "EUR", "2026-12-16T04:00:00-05:00", "Medium")]}
    cal.set_client(ForexFactoryClient(transport=ff_transport(calls, lambda: feed["v"])))
    r = cal.refresh(db, NOW)
    assert r["refreshed"] and r["events"] == 2 and len(calls) == 1
    risk = cal.event_risk(db, ["EUR", "USD"], NOW)  # FOMC at 14:15 UTC, 15 minutes away
    assert risk["known"] and [b["title"] for b in risk["blocking"]] == ["FOMC Statement"]
    assert cal.event_risk(db, ["GBP", "JPY"], NOW)["blocking"] == []
    assert cal.refresh(db, NOW + timedelta(hours=1))["reason"] == "fresh" and len(calls) == 1
    # The release moves: the next refresh (3 hours later) replaces the week, so the old time disappears.
    feed["v"] = [ff_event("FOMC Statement", "USD", "2026-12-17T09:15:00-05:00"),
                 ff_event("German Ifo", "EUR", "2026-12-14T04:00:00-05:00", "Medium")]
    assert cal.refresh(db, NOW + timedelta(hours=3))["refreshed"] and len(calls) == 2
    assert cal.event_risk(db, ["USD"], NOW)["blocking"] == []
    assert [e["title"] for e in cal.upcoming(db, NOW, 7)] == ["FOMC Statement"]


def test_forex_factory_errors_and_stale_data(db):
    calls = []
    cal.set_client(ForexFactoryClient(transport=ff_transport(calls, [])))
    r = cal.refresh(db, NOW)
    assert r["reason"] == "error" and "empty" in r["message"]
    assert cal.event_risk(db, ["USD"], NOW)["known"] is False  # never read -> news unknown -> trades blocked
    cal.set_client(ForexFactoryClient(transport=ff_transport(calls, {"error": "x"}, status=429)))
    assert cal.refresh(db, NOW + timedelta(minutes=10))["reason"] == "backoff"
    assert "slow down" in cal.refresh(db, NOW + timedelta(minutes=61))["message"]
    cal.set_client(ForexFactoryClient(transport=ff_transport(calls, [ff_event("CPI", "USD", "2026-12-17T08:30:00-05:00")])))
    assert cal.refresh(db, NOW + timedelta(hours=2, minutes=5))["refreshed"]
    assert cal.event_risk(db, ["USD"], NOW + timedelta(hours=3))["known"] is True
    assert cal.event_risk(db, ["USD"], NOW + timedelta(hours=29))["known"] is False  # stale after 26 hours


def test_forex_factory_is_the_default_calendar():
    from app.core.config import Settings
    assert Settings.model_fields["calendar_provider"].default == "forexfactory"


# ---------- analysis on generated candles ----------

def trend_frame(n=300, step=0.0006, seed=4):
    rng = np.random.default_rng(seed)
    c = 1.1 + np.cumsum(step + rng.normal(0, 0.0012, n))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.0004, "low": np.minimum(o, c) - 0.0004, "close": c,
                         "volume": 100, "complete": True},
                        index=pd.date_range("2026-06-01", periods=n, freq="h", tz="UTC"))


def test_analyse_frame_bullish_trend():
    a = analyse_frame(trend_frame(), "EUR_USD")
    assert a["ok"] and a["bias"] == "bullish" and a["atr_pips"] > 0
    assert a["ema"]["ema200"] < a["close"]
    assert analyse_frame(trend_frame(100), "EUR_USD")["ok"] is False  # too short


def base_tf(bias="bullish", **kw):
    t = {"ok": True, "bias": bias, "close": 1.1000, "atr": 0.0010, "rsi": 50.0,
         "ema": {"ema20": 1.1002, "ema50": 1.0990, "ema200": 1.0900},
         "support": {"low": 1.0980, "high": 1.0985, "mid": 1.0982, "touches": 3},
         "resistance": {"low": 1.1040, "high": 1.1045, "mid": 1.1042, "touches": 2},
         "structure": {"trend": "up", "last_swing_low": 1.0980, "last_swing_high": 1.1030},
         "break_of_structure": None, "adx_rising": False,
         "regime": {"regime": "trending", "adx": 28.0, "direction": "up"},
         "volatility": {"state": "normal", "percentile": 50}, "atr_pips": 10.0,
         "data": {"live": True, "quality_ok": True}}
    t.update(kw)
    return t


def test_scanner_trend_pullback_and_invalidation():
    tfs = {"D": base_tf(), "H4": base_tf(), "H1": base_tf()}
    cands = scanner.scan("EUR_USD", {"timeframes": tfs})
    pb = next(c for c in cands if c["setup"] == "Trend pullback")
    assert pb["direction"] == "buy" and pb["status"] == "untested"
    assert pb["invalidation"] < 1.1000 and pb["risk_pips"] == pytest.approx(25.0)
    # Higher timeframes disagree -> no pullback candidate
    tfs["H4"] = base_tf("bearish")
    assert not any(c["setup"] == "Trend pullback" for c in scanner.scan("EUR_USD", {"timeframes": tfs}))


def test_scanner_breakout_needs_agreement_and_rising_adx():
    h1 = base_tf(break_of_structure="bullish", adx_rising=True, close=1.1035, ema={"ema20": 1.1, "ema50": 1.09, "ema200": 1.08})
    tfs = {"D": base_tf(), "H4": base_tf(), "H1": h1}
    assert any(c["setup"] == "Breakout" for c in scanner.scan("EUR_USD", {"timeframes": tfs}))
    tfs["H1"] = {**h1, "adx_rising": False}
    assert not any(c["setup"] == "Breakout" for c in scanner.scan("EUR_USD", {"timeframes": tfs}))


def test_scanner_range_reversion():
    h4 = base_tf("neutral", regime={"regime": "ranging", "adx": 15.0, "direction": None},
                 support={"low": 1.0990, "high": 1.0998, "mid": 1.0994, "touches": 4})
    h1 = base_tf("neutral", rsi=30.0)
    cands = scanner.scan("EUR_USD", {"timeframes": {"D": base_tf("neutral"), "H4": h4, "H1": h1}})
    rr = next(c for c in cands if c["setup"] == "Range reversion")
    assert rr["direction"] == "buy" and rr["invalidation"] < 1.0990


def good_price(**kw):
    p = {"spread_pips": 1.2, "stale": False, "age_seconds": 1}
    p.update(kw)
    return p


def analysis(align="aligned_bullish"):
    return {"alignment": align, "timeframes": {"D": base_tf(), "H4": base_tf(), "H1": base_tf()}}


def test_conditions_suitable_and_failures():
    ev = {"known": True, "blocking": [], "next": None}
    assert conditions.evaluate("EUR_USD", good_price(), analysis(), ev, NOW)["status"] == "suitable"
    wide = conditions.evaluate("EUR_USD", good_price(spread_pips=4.0), analysis(), ev, NOW)
    assert wide["status"] == "stand_aside" and any(c["name"] == "Spread" and c["status"] == "fail" for c in wide["checks"])
    news = {"known": True, "blocking": [{"title": "NFP", "currency": "USD", "minutes_away": 10}], "next": None}
    assert conditions.evaluate("EUR_USD", good_price(), analysis(), news, NOW)["status"] == "stand_aside"
    weekend = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    assert conditions.evaluate("EUR_USD", good_price(), analysis(), ev, weekend)["status"] == "stand_aside"
    assert conditions.evaluate("EUR_USD", None, analysis(), ev, NOW)["status"] == "stand_aside"
    unknown = {"known": False, "blocking": [], "next": None}
    assert conditions.evaluate("EUR_USD", good_price(), analysis("mixed"), unknown, NOW)["status"] == "caution"


# ---------- endpoints with an OANDA-format mock ----------

def oanda_like(request: httpx.Request):
    if request.url.path.endswith("/pricing"):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
        return httpx.Response(200, json={"prices": [{"instrument": i, "time": now, "bids": [{"price": "1.10000"}],
                                                     "asks": [{"price": "1.10010"}], "tradeable": True}
                                                    for i in request.url.params["instruments"].split(",")]})
    step = {"W": 10080, "D": 1440, "H4": 240, "H1": 60, "M30": 30, "M15": 15, "M5": 5, "M1": 1}[request.url.params["granularity"]]
    df = trend_frame(int(request.url.params["count"]))
    t0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
    candles, t = [], t0
    for _, r in df.iterrows():
        candles.append({"time": t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z"), "volume": 10, "complete": True,
                        "mid": {"o": f"{r.open:.5f}", "h": f"{r.high:.5f}", "l": f"{r.low:.5f}", "c": f"{r.close:.5f}"}})
        t += timedelta(minutes=step)
    return httpx.Response(200, json={"candles": candles})


def test_analysis_and_scan_endpoints(client, auth):
    market.set_adapter(OandaAdapter("tok", "001", transport=httpx.MockTransport(oanda_like)))
    a = client.get("/api/analysis/EUR_USD", headers=auth).json()
    assert set(a["timeframes"]) == {"D", "H4", "H1"} and a["conditions"]["status"] in ("suitable", "caution", "stand_aside")
    assert "untested" in a["disclaimer"]
    s = client.get("/api/analysis/scan", headers=auth).json()
    assert len(s["pairs"]) == 7 and s["calendar_connected"] is False
    assert client.get("/api/analysis/DOGE_USD", headers=auth).status_code == 404


def test_timeframe_ladder_on_demand(client, auth):
    seen = []

    def spy(request):
        if "granularity" in request.url.params:
            seen.append(request.url.params["granularity"])
        return oanda_like(request)
    market.set_adapter(OandaAdapter("tok", "001", transport=httpx.MockTransport(spy)))
    a = client.get("/api/analysis/EUR_USD/ladder", headers=auth).json()
    assert [r["timeframe"] for r in a["timeframes"]] == ["W", "D", "H4", "H1", "M30", "M15"]
    assert "M1" not in seen and "M5" not in seen          # never fetched unless asked for
    assert a["verdict"] and a["summary"] and all(r["ok"] for r in a["timeframes"])
    b = client.get("/api/analysis/EUR_USD/ladder?tfs=m1,M5,H1", headers=auth).json()
    assert [r["timeframe"] for r in b["timeframes"]] == ["H1", "M5", "M1"]   # always highest first
    assert client.get("/api/analysis/EUR_USD/ladder?tfs=Y", headers=auth).status_code == 422


def test_scan_without_provider(client, auth):
    r = client.get("/api/analysis/scan", headers=auth)
    assert r.status_code == 503


def test_ff_uses_relay_when_direct_fetch_fails():
    import httpx
    from datetime import datetime, timezone
    from app.calendar.provider import ForexFactoryClient, FF_URL
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if str(request.url) == FF_URL:
            return httpx.Response(403, text="<html>Request Denied</html>")
        return httpx.Response(200, json=[{"title": "CPI m/m", "country": "USD", "date": "2026-12-17T08:30:00-05:00",
                                          "impact": "High", "forecast": "0.2%", "previous": "0.3%"}])
    c = ForexFactoryClient(transport=httpx.MockTransport(handler), relay_url="https://site.example/feeds/ff-week.json")
    events, skipped, truncated = c.fetch_events(datetime.now(timezone.utc))
    assert len(events) == 1 and seen == [FF_URL, "https://site.example/feeds/ff-week.json"]


def test_ff_without_relay_reports_the_direct_error():
    import httpx
    import pytest
    from datetime import datetime, timezone
    from app.calendar.provider import CalendarError, ForexFactoryClient
    c = ForexFactoryClient(transport=httpx.MockTransport(lambda r: httpx.Response(403, text="no")))
    with pytest.raises(CalendarError, match="403"):
        c.fetch_events(datetime.now(timezone.utc))
