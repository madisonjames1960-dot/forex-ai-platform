"""Calendar refresh within the free plan's budget, storage, and event-risk lookups."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.calendar.provider import CALLS_PER_REFRESH, COUNTRY_BATCHES, CalendarError, FinanceCalendarClient, parse_events
from app.core.config import get_settings
from app.db.models import ApiUsage, EconomicEvent

PROVIDER = FinanceCalendarClient.name
_client_override: FinanceCalendarClient | None = None


def set_client(client: FinanceCalendarClient | None) -> None:
    global _client_override
    _client_override = client


def _client() -> FinanceCalendarClient:
    return _client_override or FinanceCalendarClient(get_settings().finance_calendar_api_key)


def configured() -> bool:
    return _client_override is not None or bool(get_settings().finance_calendar_api_key)


def _day(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def usage(db: Session, now: datetime) -> dict:
    s = get_settings()
    today = db.get(ApiUsage, (PROVIDER, _day(now)))
    month_start = _day(now).replace(day=1)
    month_calls = db.scalar(select(func.coalesce(func.sum(ApiUsage.calls), 0))
                            .where(ApiUsage.provider == PROVIDER, ApiUsage.day >= month_start)) or 0
    last_ok = db.scalar(select(func.max(ApiUsage.last_success_at)).where(ApiUsage.provider == PROVIDER))
    last_err = today.last_error if today else None
    return {"calls_today": today.calls if today else 0, "daily_limit": s.calendar_daily_limit,
            "calls_this_month": int(month_calls), "monthly_limit": s.calendar_monthly_limit,
            "last_success_at": last_ok.isoformat() if last_ok else None, "last_error": last_err}


def _record(db: Session, now: datetime, calls: int, ok: bool, error: str | None):
    row = db.get(ApiUsage, (PROVIDER, _day(now)))
    if row is None:
        row = ApiUsage(provider=PROVIDER, day=_day(now), calls=0)
        db.add(row)
    row.calls += calls
    row.last_attempt_at = now
    if ok:
        row.last_success_at, row.last_error = now, None
    else:
        row.last_error = error
    db.commit()


def refresh(db: Session, now: datetime | None = None, force: bool = False) -> dict:
    """Fetch the next 7 days if due and within budget. Returns what happened, never raises for budget."""
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    if not configured():
        return {"refreshed": False, "reason": "not_configured"}
    u = usage(db, now)
    last_ok = datetime.fromisoformat(u["last_success_at"]) if u["last_success_at"] else None
    if not force and last_ok and now - last_ok < timedelta(hours=s.calendar_refresh_hours):
        return {"refreshed": False, "reason": "fresh"}
    today = db.get(ApiUsage, (PROVIDER, _day(now)))
    if not force and today and today.last_error and today.last_attempt_at and \
       now - today.last_attempt_at < timedelta(minutes=s.calendar_retry_minutes):
        return {"refreshed": False, "reason": "backoff", "message": today.last_error}
    if u["calls_today"] + CALLS_PER_REFRESH > s.calendar_daily_limit or \
       u["calls_this_month"] + CALLS_PER_REFRESH > s.calendar_monthly_limit:
        return {"refreshed": False, "reason": "budget"}

    client, events, skipped, truncated, calls = _client(), [], 0, False, 0
    try:
        for batch in COUNTRY_BATCHES:
            calls += 1
            ev, sk, tr = parse_events(client.fetch(batch, now.date()))
            events += ev
            skipped += sk
            truncated |= tr
    except CalendarError as e:
        _record(db, now, calls, False, str(e))
        return {"refreshed": False, "reason": "error", "message": str(e)}

    # Replace the stored window so moved or cancelled releases disappear.
    window_end = _day(now) + timedelta(days=7)
    db.execute(delete(EconomicEvent).where(EconomicEvent.provider == PROVIDER,
                                           EconomicEvent.time >= _day(now), EconomicEvent.time < window_end))
    if events:
        rows = [dict(provider=PROVIDER, external_id=e.external_id, title=e.title, country=e.country, currency=e.currency,
                     time=e.time, impact=e.impact, all_day=e.all_day) for e in events]
        stmt = insert(EconomicEvent).values(rows).on_conflict_do_nothing(index_elements=["provider", "external_id"])
        db.execute(stmt)
    db.commit()
    _record(db, now, calls, True, None)
    return {"refreshed": True, "events": len(events), "skipped": skipped, "truncated": truncated}


def upcoming(db: Session, now: datetime, days: int = 7, currencies: list[str] | None = None) -> list[dict]:
    q = select(EconomicEvent).where(EconomicEvent.time >= now - timedelta(hours=2),
                                    EconomicEvent.time < now + timedelta(days=days)).order_by(EconomicEvent.time)
    if currencies:
        q = q.where(EconomicEvent.currency.in_(currencies))
    return [{"title": e.title, "country": e.country, "currency": e.currency, "time": e.time.isoformat(),
             "impact": e.impact, "all_day": e.all_day,
             "minutes_away": round((e.time - now).total_seconds() / 60)} for e in db.scalars(q).all()]


def event_risk(db: Session, currencies: list[str], now: datetime) -> dict:
    """High-impact events for these currencies within the block window around now."""
    s = get_settings()
    if not configured():
        return {"known": False, "blocking": [], "next": None}
    w = timedelta(minutes=s.event_block_minutes)
    rows = db.scalars(select(EconomicEvent).where(
        EconomicEvent.currency.in_(currencies), EconomicEvent.impact == "high", EconomicEvent.all_day.is_(False),
        EconomicEvent.time >= now - w, EconomicEvent.time <= now + timedelta(days=7)).order_by(EconomicEvent.time)).all()
    blocking = [r for r in rows if abs((r.time - now).total_seconds()) <= w.total_seconds()]
    nxt = next((r for r in rows if r.time > now), None)
    fmt = lambda r: {"title": r.title, "currency": r.currency, "time": r.time.isoformat(),  # noqa: E731
                     "minutes_away": round((r.time - now).total_seconds() / 60)}
    has_data = db.scalar(select(func.count(ApiUsage.provider)).where(ApiUsage.provider == PROVIDER,
                                                                     ApiUsage.last_success_at.is_not(None))) > 0
    return {"known": has_data, "blocking": [fmt(r) for r in blocking], "next": fmt(nxt) if nxt else None}
