"""Execution lock: one order at a time per trading account.

The 5-minute cycle, an "Approve" tap and a "Find a trade now" press can run at the same moment on different servers.
Before any order is sent, this takes a lease (app/db/lease.py) for the account (user + broker + account). A second
sender waits up to a few seconds; if it is still held it gives up instead of sending, so two orders can never race
for the same account. It is released as soon as the order step ends (also on errors), and expires by itself.
"""
import hashlib
import time
from contextlib import contextmanager

from sqlalchemy.orm import Session

WAIT_SECONDS = 8.0


class ExecutionBusy(Exception):
    """Another order for this account is being sent right now."""


def lock_key(user_id: int | None, broker: str, account_id: int | None) -> int:
    raw = f"forexai-exec:{user_id or 0}:{broker}:{account_id or 0}".encode()
    return int(hashlib.sha256(raw).hexdigest()[:15], 16)


LEASE_SECONDS = 120  # longest an order step may hold it (Exness confirmations can take ~30 s); then it expires


@contextmanager
def execution_lock(db: Session, user_id: int | None, broker: str, account_id: int | None, wait: float = WAIT_SECONDS):
    from app.db import lease
    name = f"exec:{lock_key(user_id, broker, account_id)}"
    engine = db.get_bind()
    end = time.monotonic() + wait
    while True:
        owner = lease.acquire(engine, name, LEASE_SECONDS)
        if owner:
            break
        if time.monotonic() >= end:
            raise ExecutionBusy("Another order for this account is being sent right now. Try again in a moment.")
        time.sleep(0.25)
    try:
        yield
    finally:
        lease.release(engine, name, owner)
