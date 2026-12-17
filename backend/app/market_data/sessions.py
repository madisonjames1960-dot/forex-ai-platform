"""Trading session status computed from real local times (handles daylight saving)."""
from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.market_data.validation import fx_market_open

SESSIONS = [
    # name, timezone, local open, local close
    ("Sydney", "Australia/Sydney", time(7), time(16)),
    ("Tokyo (Asian)", "Asia/Tokyo", time(9), time(18)),
    ("London", "Europe/London", time(8), time(17)),
    ("New York", "America/New_York", time(8), time(17)),
]


def session_status(now: datetime) -> dict:
    fx_open = fx_market_open(now)
    out = []
    for name, tz, start, end in SESSIONS:
        local = now.astimezone(ZoneInfo(tz))
        is_weekday = local.weekday() < 5
        active = fx_open and is_weekday and start <= local.time() < end
        out.append({"name": name, "active": active, "local_time": local.strftime("%H:%M"),
                    "hours": f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')} local"})
    return {"market_open": fx_open, "sessions": out, "utc_time": now.isoformat()}
