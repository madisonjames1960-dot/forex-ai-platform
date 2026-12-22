"""Lease locks: one holder at a time, released by the holder, and never stuck longer than the lease."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.db import lease
from app.db.session import get_engine
from app.execution.lock import ExecutionBusy, execution_lock
from tests.test_trading import db  # noqa: F401


def test_one_holder_then_release():
    e = get_engine()
    a = lease.acquire(e, "t:1", 60)
    assert a and lease.acquire(e, "t:1", 60) is None  # held
    lease.release(e, "t:1", "not-the-owner")  # a stranger can't release it
    assert lease.acquire(e, "t:1", 60) is None
    lease.release(e, "t:1", a)
    assert lease.acquire(e, "t:1", 60)


def test_a_holder_that_died_does_not_block_forever():
    e = get_engine()
    assert lease.acquire(e, "t:2", 60)
    with e.begin() as c:  # the holder was cut off long ago (its lease ran out)
        c.execute(text("UPDATE leases SET until = :t WHERE name = 't:2'"),
                  {"t": datetime.now(timezone.utc) - timedelta(seconds=1)})
    assert lease.acquire(e, "t:2", 60)


def test_execution_lock_blocks_a_second_sender(db):  # noqa: F811
    import pytest
    with execution_lock(db, 1, "paper", None):
        with pytest.raises(ExecutionBusy):
            with execution_lock(db, 1, "paper", None, wait=0.3):
                pass
    with execution_lock(db, 1, "paper", None):  # released after the first one finished
        pass
