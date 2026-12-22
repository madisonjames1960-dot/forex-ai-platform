"""Lease locks: one holder at a time for a named job (a user's trading cycle, orders for one account).

Postgres advisory locks belong to one database connection. Through Neon's pooled address each transaction may run on
a different connection, so an unlock can reach the wrong one and the lock stays held for hours (seen live: a user's
cycle skipped as "already running"). A lease is a row taken and released in single statements, and it expires on its
own if the holder dies, so nothing can stay locked for longer than `seconds`.
"""
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.engine import Engine


def acquire(engine: Engine, name: str, seconds: float) -> str | None:
    """The owner token if taken, else None (someone else holds an unexpired lease)."""
    me = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        got = conn.execute(text(
            "INSERT INTO leases (name, owner, until) VALUES (:n, :o, :u) "
            "ON CONFLICT (name) DO UPDATE SET owner = EXCLUDED.owner, until = EXCLUDED.until "
            "WHERE leases.until < :now RETURNING owner"),
            {"n": name, "o": me, "u": now + timedelta(seconds=seconds), "now": now}).scalar()
    return me if got == me else None


def release(engine: Engine, name: str, owner: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM leases WHERE name = :n AND owner = :o"), {"n": name, "o": owner})
