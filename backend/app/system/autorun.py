"""Each user's own Start/Stop switch for automatic trading, run by the server itself.

While at least one active user has their switch on (system_state.auto_run_on), a background thread runs one round
every AUTO_RUN_MINUTES: the trading cycle of each user whose switch is on, and nobody else's. It also asks the
server's own public address for /api/health, because a free Render server sleeps after 15 minutes without outside
requests. While every switch is off it does nothing, so the server can sleep and use no hours.
The switches live in the database, so after a restart the thread picks up where it was.
"""
import logging
import os
import threading
import time
import traceback
from datetime import datetime, timezone

import httpx

from app.core.config import get_settings
from app.db.session import get_db

log = logging.getLogger("autorun")
_stop = threading.Event()
CHECK_SECONDS = 30  # how often the thread looks while a switch is on
IDLE_SECONDS = 300  # how often it looks while every switch is off (so the database can rest)
_poke = threading.Event()  # set when someone presses Start or Stop, so the change is seen at once


def poke() -> None:
    _poke.set()
PING_SECONDS = 300  # keep-awake request while on (Render sleeps after 15 minutes)


def _settings_row(db):
    from app.core.platform import platform_settings
    return platform_settings(db)


LOCKED = "Automatic trading is off until the owner approves it. You can still run a check yourself."


def allowed() -> bool:
    return bool(get_settings().auto_trading_allowed)


def users_on(db) -> set[int]:
    """Active users whose own switch is on (none while the owner hasn't approved automatic trading)."""
    if not allowed():
        return set()
    from sqlalchemy import select
    from app.db.models import SystemState, User
    q = select(SystemState.user_id).join(User, User.id == SystemState.user_id).where(
        SystemState.auto_run_on.is_(True), User.is_active.is_(True))
    return set(db.scalars(q.execution_options(all_users=True)).all())


def is_on(db) -> bool:
    return bool(users_on(db))


def due(last_at: datetime | None, now: datetime, minutes: float) -> bool:
    return last_at is None or (now - last_at).total_seconds() >= minutes * 60 - 5


def _summary(out: dict) -> str:
    cycles = out.get("cycles", {})
    errors = sum(1 for c in cycles.values() if isinstance(c, dict) and c.get("error"))
    text = f"{len(cycles)} account(s) checked in {out.get('seconds', 0)} s"
    if errors:
        text += f", {errors} with an error"
    if out.get("waiting"):
        text += f", {out['waiting']} waiting for the next round"
    return text[:500]


def run_round_if_due(now: datetime | None = None) -> dict | None:
    """Run one round when the switch is on and the last round is old enough. Returns the round's result or None."""
    from app.system.cron import run_tick
    now = now or datetime.now(timezone.utc)
    gen = get_db()
    db = next(gen)
    try:
        only = users_on(db)
        row = _settings_row(db)
        if not only or not due(row.auto_run_last_at, now, get_settings().auto_run_minutes):
            return None
        row.auto_run_last_at = now  # claim this round first, so a restart can't run it twice
        db.commit()
    finally:
        db.close()
    gen = get_db()
    db = next(gen)
    try:
        out = run_tick(db, only=only)  # closes db itself before the cycles
    except Exception as e:
        log.error("automatic trading round failed: %s", traceback.format_exc())
        out = {"cycles": {}, "error": f"{type(e).__name__}: {e}"[:300]}
    gen = get_db()
    db = next(gen)
    try:
        row = _settings_row(db)
        row.auto_run_last_result = out.get("error") or _summary(out)
        db.commit()
    finally:
        db.close()
    return out


def _ping_self() -> None:
    url = (get_settings().public_base_url or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not url:
        return
    try:
        httpx.get(f"{url}/api/health", timeout=20.0)
    except Exception as e:  # a missed ping only risks a nap; the next round wakes it again
        log.warning("keep-awake request failed: %s", e)


def loop() -> None:
    last_ping = 0.0
    on = False
    while not _stop.is_set():
        try:
            gen = get_db()
            db = next(gen)
            try:
                on = is_on(db)
            finally:
                db.close()
            if on:
                run_round_if_due()
                if time.monotonic() - last_ping >= PING_SECONDS:
                    _ping_self()
                    last_ping = time.monotonic()
        except Exception:  # keep the last known state: a short database hiccup must not slow trading rounds
            log.error("automatic trading loop error: %s", traceback.format_exc())
        _poke.wait(CHECK_SECONDS if on else IDLE_SECONDS)
        _poke.clear()


def switch_all_off() -> int:
    """Turn every person's switch off (used while automatic trading isn't approved). Returns how many were on."""
    from sqlalchemy import update
    from app.db.models import SystemState
    gen = get_db()
    db = next(gen)
    try:
        n = db.execute(update(SystemState).where(SystemState.auto_run_on.is_(True))
                       .values(auto_run_on=False, auto_run_changed_at=datetime.now(timezone.utc))
                       .execution_options(all_users=True)).rowcount
        n += db.execute(update(SystemState).where(SystemState.auto_approve.is_(True))  # "place without my tap"
                        .values(auto_approve=False, auto_approve_at=None)
                       .execution_options(all_users=True)).rowcount
        db.commit()
        return n or 0
    finally:
        db.close()


def _switch_off_when_database_answers() -> None:
    """Background: switch every person's automatic trading off, retrying every 10 minutes until the database answers."""
    while not _stop.is_set():
        try:
            n = switch_all_off()
            log.info("automatic trading not approved: %s switch(es) turned off", n)
            return
        except Exception as e:
            log.warning("couldn't turn automatic trading switches off yet: %s", str(e).splitlines()[0][:200])
        _stop.wait(600)


def start_thread() -> threading.Thread:
    _stop.clear()
    if not allowed():  # manual trading: no rounds, no keep-awake requests; make sure every switch is off
        t = threading.Thread(target=_switch_off_when_database_answers, name="auto-run-off", daemon=True)
        t.start()
        return t
    t = threading.Thread(target=loop, name="auto-run", daemon=True)
    t.start()
    return t


def stop_thread() -> None:
    _stop.set()
    _poke.set()
