"""Calendar refresh within the provider's budget, storage, and event-risk lookups."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.calendar.provider import CalendarError, FinanceCalendarClient, ForexFactoryClient
from app.core.config import get_settings
from app.db.models import ApiUsage, EconomicEvent

_client_override = None


def set_client(client) -> None:
    global _client_override
    _client_override = client


def provider_name() -> str:
    if _client_override is not None:
        return _client_override.name
    p = get_settings().calendar_provider.strip().lower()
    return p if p in (ForexFactoryClient.name, FinanceCalendarClient.name) else "none"


def _client():
    if _client_override is not None:
        return _client_override
    if provider_name() == ForexFactoryClient.name:
        return ForexFactoryClient(relay_url=get_settings().ff_relay_url.strip())
    return FinanceCalendarClient(get_settings().finance_calendar_api_key)


def configured() -> bool:
    name = provider_name()
    if _client_override is not None or name == ForexFactoryClient.name:
        return True
    return name == FinanceCalendarClient.name and bool(get_settings().finance_calendar_api_key)


def _limits() -> tuple[int, int, float]:
    """(daily calls, monthly calls, hours between refreshes) for the current provider."""
    s = get_settings()
    if provider_name() == ForexFactoryClient.name:
        return s.ff_daily_limit, s.ff_daily_limit * 31, s.ff_refresh_hours
    return s.calendar_daily_limit, s.calendar_monthly_limit, s.calendar_refresh_hours


def _day(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def usage(db: Session, now: datetime) -> dict:
    prov = provider_name()
    daily, monthly, _ = _limits()
    today = db.get(ApiUsage, (prov, _day(now)))
    month_start = _day(now).replace(day=1)
    month_calls = db.scalar(select(func.coalesce(func.sum(ApiUsage.calls), 0))
                            .where(ApiUsage.provider == prov, ApiUsage.day >= month_start)) or 0
    last_ok = db.scalar(select(func.max(ApiUsage.last_success_at)).where(ApiUsage.provider == prov))
    last_err = today.last_error if today else None
    return {"calls_today": today.calls if today else 0, "daily_limit": daily,
            "calls_this_month": int(month_calls), "monthly_limit": monthly, "provider": prov,
            "last_success_at": last_ok.isoformat() if last_ok else None, "last_error": last_err}


def _record(db: Session, now: datetime, calls: int, ok: bool, error: str | None):
    prov = provider_name()
    row = db.get(ApiUsage, (prov, _day(now)))
    if row is None:
        row = ApiUsage(provider=prov, day=_day(now), calls=0)
        db.add(row)
    row.calls += calls
    row.last_attempt_at = now
    if ok:
        row.last_success_at, row.last_error = now, None
    else:
        row.last_error = error
    db.commit()


def refresh(db: Session, now: datetime | None = None, force: bool = False) -> dict:
    """Fetch the calendar if due and within budget. Returns what happened, never raises for budget."""
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    if not configured():
        return {"refreshed": False, "reason": "not_configured"}
    prov = provider_name()
    daily, monthly, every_hours = _limits()
    u = usage(db, now)
    last_ok = datetime.fromisoformat(u["last_success_at"]) if u["last_success_at"] else None
    if not force and last_ok and now - last_ok < timedelta(hours=every_hours):
        return {"refreshed": False, "reason": "fresh"}
    today = db.get(ApiUsage, (prov, _day(now)))
    if not force and today and today.last_error and today.last_attempt_at and \
       now - today.last_attempt_at < timedelta(minutes=s.calendar_retry_minutes):
        return {"refreshed": False, "reason": "backoff", "message": today.last_error}
    client = _client()
    calls = client.calls_per_refresh
    if u["calls_today"] + calls > daily or u["calls_this_month"] + calls > monthly:
        return {"refreshed": False, "reason": "budget"}

    try:
        events, skipped, truncated = client.fetch_events(now)
    except CalendarError as e:
        _record(db, now, calls, False, str(e))
        return {"refreshed": False, "reason": "error", "message": str(e)}

    # Replace the stored window so moved or cancelled releases disappear.
    start, end = client.window(now, events)
    db.execute(delete(EconomicEvent).where(EconomicEvent.provider == prov,
                                           EconomicEvent.time >= start, EconomicEvent.time < end))
    if events:
        rows = [dict(provider=prov, external_id=e.external_id, title=e.title, country=e.country, currency=e.currency,
                     time=e.time, impact=e.impact, all_day=e.all_day, forecast=e.forecast, previous=e.previous,
                     actual=e.actual) for e in events]
        stmt = insert(EconomicEvent).values(rows).on_conflict_do_nothing(index_elements=["provider", "external_id"])
        db.execute(stmt)
    db.commit()
    _record(db, now, calls, True, None)
    return {"refreshed": True, "events": len(events), "skipped": skipped, "truncated": truncated}


def upcoming(db: Session, now: datetime, days: int = 7, currencies: list[str] | None = None) -> list[dict]:
    # High and medium impact (plus holidays); low-impact releases rarely move prices and would crowd the list.
    q = select(EconomicEvent).where(EconomicEvent.provider == provider_name(),
                                    or_(EconomicEvent.impact != "low", EconomicEvent.all_day.is_(True)),
                                    EconomicEvent.time >= now - timedelta(hours=2),
                                    EconomicEvent.time < now + timedelta(days=days)).order_by(EconomicEvent.time)
    if currencies:
        q = q.where(EconomicEvent.currency.in_(currencies))
    return [{"title": e.title, "country": e.country, "currency": e.currency, "time": e.time.isoformat(),
             "impact": e.impact, "all_day": e.all_day, "forecast": e.forecast, "previous": e.previous, "actual": e.actual,
             "minutes_away": round((e.time - now).total_seconds() / 60)} for e in db.scalars(q).all()]


def event_risk(db: Session, currencies: list[str], now: datetime) -> dict:
    """High-impact events for these currencies within the block window around now.
    "known" is True only when the calendar was read successfully in the last calendar_stale_hours."""
    s = get_settings()
    if not configured():
        return {"known": False, "blocking": [], "next": None}
    prov = provider_name()
    w = timedelta(minutes=s.event_block_minutes)
    rows = db.scalars(select(EconomicEvent).where(
        EconomicEvent.provider == prov,
        EconomicEvent.currency.in_(currencies), EconomicEvent.impact == "high", EconomicEvent.all_day.is_(False),
        EconomicEvent.time >= now - w, EconomicEvent.time <= now + timedelta(days=7)).order_by(EconomicEvent.time)).all()
    blocking = [r for r in rows if abs((r.time - now).total_seconds()) <= w.total_seconds()]
    nxt = next((r for r in rows if r.time > now), None)
    fmt = lambda r: {"title": r.title, "currency": r.currency, "time": r.time.isoformat(),  # noqa: E731
                     "minutes_away": round((r.time - now).total_seconds() / 60)}
    last_ok = db.scalar(select(func.max(ApiUsage.last_success_at)).where(ApiUsage.provider == prov))
    known = last_ok is not None and now - last_ok <= timedelta(hours=s.calendar_stale_hours)
    return {"known": known, "blocking": [fmt(r) for r in blocking], "next": fmt(nxt) if nxt else None}
