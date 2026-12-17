"""Finance Calendar adapter (https://www.financecalendar.com/api/reference/).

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

import httpx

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
        out.append(Event(ext, str(title)[:255], country[:8], ccy[:8], when, impact, all_day))
    return out, skipped, truncated


class FinanceCalendarClient:
    name = "financecalendar"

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
