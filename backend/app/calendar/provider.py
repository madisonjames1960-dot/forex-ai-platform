"""Economic calendar adapters.

1. Forex Factory weekly feed (the default): free, no key, this week's events (Sunday to Saturday) with
   High/Medium/Low impact. Personal use. Fetched gently (every few hours) because it is a free feed.
2. Finance Calendar (https://www.financecalendar.com/api/reference/), used when CALENDAR_PROVIDER=financecalendar.

Free Developer plan: /calendar covers UTC today..today+6, max 20 records per response,
up to 3 countries per request, 10 calls/day, 100/month. Personal/internal use only;
a customer-facing product needs a paid plan.

The provider's free-plan field list is not fully published, so parsing is deliberately strict:
an event is used only if it has a clear time, a known country/currency and an impact level.
Anything else is counted as "skipped" and reported, never guessed.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib

import logging

import httpx

log = logging.getLogger(__name__)

BASE_URL = "https://www.financecalendar.com/wp-json/fc/v1"

COUNTRY_CCY = {"US": "USD", "EU": "EUR", "EZ": "EUR", "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR",
               "GB": "GBP", "UK": "GBP", "JP": "JPY", "AU": "AUD", "CA": "CAD", "CH": "CHF", "NZ": "NZD"}
# 8 currencies of the 7 majors, at most 3 countries per request -> 3 requests per refresh.
COUNTRY_BATCHES = [["US", "EU", "GB"], ["JP", "AU", "CA"], ["CH", "NZ"]]
CALLS_PER_REFRESH = len(COUNTRY_BATCHES)


class CalendarError(Exception):
    pass


@dataclass(frozen=True)
class Event:
    external_id: str
    title: str
    country: str
    currency: str
    time: datetime
    impact: str
    all_day: bool
    # The numbers, as text exactly as the source gives them (e.g. "0.3%", "2.50%", "215K"). None = not given.
    forecast: str | None = None
    previous: str | None = None
    actual: str | None = None


def _num(v) -> str | None:
    return None if v in (None, "") else str(v).strip()[:30] or None


def _first(d: dict, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _parse_dt(raw: dict) -> tuple[datetime | None, bool]:
    all_day = bool(_first(raw, "all_day", "allDay", "time_tbd", "tentative") or False)
    ts = _first(raw, "timestamp", "unix", "time_unix")
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts, tz=timezone.utc), all_day
    val = _first(raw, "datetime_utc", "date_utc", "utc", "datetime", "start", "time_utc")
    if val is None:
        d, t = _first(raw, "date"), _first(raw, "time")
        if d and t and ":" in str(t):
            val = f"{d}T{str(t)[:5]}:00"
        elif d:
            val, all_day = f"{d}T00:00:00", True
    if val is None:
        return None, all_day
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None, all_day
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # we request tz=UTC, so naive times are UTC
    return dt.astimezone(timezone.utc), all_day


def parse_events(payload) -> tuple[list[Event], int, bool]:
    """Returns (events, skipped_count, truncated)."""
    items, truncated = payload, False
    if isinstance(payload, dict):
        truncated = bool(payload.get("truncated", False))
        items = _first(payload, "events", "data", "items", "results", "calendar") or []
    if not isinstance(items, list):
        return [], 0, truncated
    out, skipped = [], 0
    for raw in items:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        title = _first(raw, "title", "event", "name", "release")
        country = str(_first(raw, "country", "country_code", "region") or "").upper()
        ccy = str(_first(raw, "currency", "ccy") or COUNTRY_CCY.get(country, "")).upper()
        impact = str(_first(raw, "impact", "importance") or "").lower()
        when, all_day = _parse_dt(raw)
        if not title or not ccy or impact not in ("high", "medium", "low") or when is None:
            skipped += 1
            continue
        ext = _first(raw, "id", "event_id", "uid")
        ext = str(ext) if ext is not None else hashlib.sha1(f"{title}|{country}|{when.isoformat()}".encode()).hexdigest()[:24]
        out.append(Event(ext, str(title)[:255], country[:8], ccy[:8], when, impact, all_day,
                         _num(_first(raw, "forecast", "consensus")), _num(_first(raw, "previous", "prior")),
                         _num(_first(raw, "actual"))))
    return out, skipped, truncated


class FinanceCalendarClient:
    name = "financecalendar"
    calls_per_refresh = CALLS_PER_REFRESH

    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        if not api_key:
            raise CalendarError("Economic calendar not connected. Add FINANCE_CALENDAR_API_KEY.")
        self._client = httpx.Client(base_url=BASE_URL, headers={"X-API-Key": api_key, "Accept": "application/json"},
                                    timeout=15.0, transport=transport)

    def fetch(self, countries: list[str], start: date) -> dict:
        params = {"from": start.isoformat(), "to": (start + timedelta(days=6)).isoformat(),
                  "country": ",".join(countries), "impact": "high", "limit": 20, "tz": "UTC", "format": "json"}
        try:
            r = self._client.get("/calendar", params=params)
        except httpx.HTTPError:
            raise CalendarError("Could not reach the economic calendar service.")
        if r.status_code in (401, 403):
            raise CalendarError(f"Calendar key rejected or plan limit reached ({r.status_code}).")
        if r.status_code == 429:
            raise CalendarError("Calendar daily/monthly limit reached.")
        if r.status_code >= 400:
            raise CalendarError(f"Calendar error {r.status_code}.")
        try:
            return r.json()
        except ValueError:
            raise CalendarError("Calendar sent a response that is not valid JSON.")

    def fetch_events(self, now: datetime) -> tuple[list[Event], int, bool]:
        events, skipped, truncated = [], 0, False
        for batch in COUNTRY_BATCHES:
            ev, sk, tr = parse_events(self.fetch(batch, now.date()))
            events += ev
            skipped += sk
            truncated |= tr
        return events, skipped, truncated

    def window(self, now: datetime, events: list[Event]) -> tuple[datetime, datetime]:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=7)


# ---------- Forex Factory weekly feed ----------

FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FF_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY"}


def parse_ff(payload) -> tuple[list[Event], int]:
    """Forex Factory events look like {"title", "country": "USD", "date": "2026-12-14T08:30:00-05:00",
    "impact": "High", "forecast", "previous"}. "country" is a currency code. Holidays are kept as
    all-day, low-impact events (they never block trades). Anything unclear is skipped, never guessed."""
    if not isinstance(payload, list):
        return [], 0
    out, skipped = [], 0
    for raw in payload:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        title = str(raw.get("title") or "").strip()
        ccy = str(raw.get("country") or "").strip().upper()
        impact = str(raw.get("impact") or "").strip().lower()
        all_day = impact == "holiday"
        if all_day:
            impact = "low"
        try:
            when = datetime.fromisoformat(str(raw.get("date") or ""))
        except ValueError:
            when = None
        if not title or ccy not in FF_CURRENCIES or impact not in ("high", "medium", "low") \
                or when is None or when.tzinfo is None:
            skipped += 1
            continue
        when = when.astimezone(timezone.utc)
        ext = hashlib.sha1(f"ff|{title}|{ccy}|{when.isoformat()}".encode()).hexdigest()[:24]
        num = lambda k: (str(raw.get(k)).strip()[:30] or None) if raw.get(k) not in (None, "") else None  # noqa: E731
        out.append(Event(ext, title[:255], ccy[:8], ccy[:8], when, impact, all_day,
                         num("forecast"), num("previous"), num("actual")))
    return out, skipped


class ForexFactoryClient:
    name = "forexfactory"
    calls_per_refresh = 1

    def __init__(self, transport: httpx.BaseTransport | None = None, relay_url: str = ""):
        self._client = httpx.Client(timeout=15.0, transport=transport, follow_redirects=False,
                                    headers={"Accept": "application/json", "User-Agent": "forex-ai-platform/1.0"})
        # The same weekly file, fetched through the website's own address (FF_RELAY_URL). Used only when the
        # direct fetch fails, for example when the feed turns away the server's shared outgoing address.
        self._urls = [FF_URL] + ([relay_url] if relay_url and relay_url != FF_URL else [])

    def _fetch_one(self, url: str) -> tuple[list[Event], int]:
        try:
            r = self._client.get(url)
        except httpx.HTTPError:
            raise CalendarError("Could not reach the Forex Factory calendar.")
        if r.status_code == 429:
            raise CalendarError("Forex Factory asked to slow down (429). Trying again later.")
        if r.status_code >= 400:
            raise CalendarError(f"Forex Factory calendar error {r.status_code}.")
        try:
            payload = r.json()
        except ValueError:
            raise CalendarError("Forex Factory sent a response that is not valid JSON.")
        if not isinstance(payload, list):
            raise CalendarError("Forex Factory sent an unexpected calendar format.")
        events, skipped = parse_ff(payload)
        if not events:
            raise CalendarError("Forex Factory sent an empty calendar.")
        return events, skipped

    def fetch_events(self, now: datetime) -> tuple[list[Event], int, bool]:
        first_error: CalendarError | None = None
        for i, url in enumerate(self._urls):
            try:
                events, skipped = self._fetch_one(url)
                if i > 0:
                    log.info("calendar: direct Forex Factory fetch failed (%s); used the website relay", first_error)
                return events, skipped, False
            except CalendarError as e:
                first_error = first_error or e
                log.warning("calendar: fetch %s failed: %s", "direct" if i == 0 else "relay", e)
        raise first_error or CalendarError("Could not reach the Forex Factory calendar.")

    def window(self, now: datetime, events: list[Event]) -> tuple[datetime, datetime]:
        """The feed is one whole week: replace exactly the span it covers."""
        return min(e.time for e in events), max(e.time for e in events) + timedelta(seconds=1)
