"""Execution lock: one order at a time per trading account.

The 5-minute cycle, an "Approve" tap and a "Find a trade now" press can run at the same moment on different servers.
Before any order is sent, this takes a Postgres advisory lock for the account (user + broker + account). A second
sender waits up to a few seconds; if the lock is still held it gives up instead of sending, so two orders can never
race for the same account. The lock is released as soon as the order step ends (also on errors).
"""
import hashlib
import time
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

WAIT_SECONDS = 8.0


class ExecutionBusy(Exception):
    """Another order for this account is being sent right now."""


def lock_key(user_id: int | None, broker: str, account_id: int | None) -> int:
    raw = f"forexai-exec:{user_id or 0}:{broker}:{account_id or 0}".encode()
    return int(hashlib.sha256(raw).hexdigest()[:15], 16)


@contextmanager
def execution_lock(db: Session, user_id: int | None, broker: str, account_id: int | None, wait: float = WAIT_SECONDS):
    key = lock_key(user_id, broker, account_id)
    end = time.monotonic() + wait
    # Own connection: the session commits while sending and may switch connections, but an advisory lock belongs to
    # the connection that took it. Holding it here means the unlock always reaches the same connection.
    conn = db.get_bind().connect()
    try:
        while True:
            got = conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar()
            conn.commit()
            if got:
                break
            if time.monotonic() >= end:
                raise ExecutionBusy("Another order for this account is being sent right now. Try again in a moment.")
            time.sleep(0.25)
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            conn.commit()
    finally:
        conn.close()
