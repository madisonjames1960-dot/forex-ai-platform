"""Manual approval is enforced 24/7, paper included. Only the owner's own confirmed switch turns automatic trading on;
no timer, strategy, scheduler or AI command can."""
import pytest
import pathlib
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.models import PendingOrder, Position, TradeIdea
from app.strategies.base import Signal, Strategy
from app.strategies.library import STRATEGIES
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401



@pytest.fixture(autouse=True)
def _auto_trading_approved(monkeypatch):
    """The outside timer trades only once the owner approves automatic trading (test_manual_trading.py covers off)."""
    from app.core.config import get_settings as _gs
    monkeypatch.setattr(_gs(), "auto_trading_allowed", True)

def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def paper_with_strategy(client, auth, db):
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    assert client.post("/api/system/mode", headers=auth, json={"mode": "paper"}).status_code == 200


def test_paper_trades_wait_for_approval_by_default(client, auth, db, fake):
    paper_with_strategy(client, auth, db)
    assert st.system_state(db).auto_approve is False
    run_cycle(db, NOW)
    assert count(db, Position) == 0 and count(db, TradeIdea) == 1
    assert db.scalar(select(TradeIdea)).status == "pending"


def test_no_automatic_switch_at_night_or_after_an_old_window_ends(client, auth, db, fake):
    paper_with_strategy(client, auth, db)
    s = st.system_state(db)
    s.ask_until = NOW - timedelta(hours=3)  # an old "until 17:00 New York" window that has ended
    db.commit()
    night = datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc)  # after 17:00 New York, the old switch-over time
    fake.last_h1 = night.replace(minute=0) - timedelta(hours=1)
    run_cycle(db, night)
    assert count(db, Position) == 0 and count(db, TradeIdea) == 1


def test_automatic_needs_the_owners_exact_sentence(client, auth, db, fake):
    paper_with_strategy(client, auth, db)
    for bad in ("", "yes", "i want automatic trades please"):
        r = client.post("/api/trading/automatic", headers=auth, json={"on": True, "confirm": bad})
        assert r.status_code == 422
    assert st.system_state(db).auto_approve is False
    run_cycle(db, NOW)
    assert count(db, Position) == 0

    r = client.post("/api/trading/automatic", headers=auth, json={"on": True, "confirm": "I want automatic trades"})
    assert r.status_code == 200 and r.json()["approval_required"] is False
    fake.last_h1 = NOW.replace(minute=0)
    run_cycle(db, NOW + timedelta(hours=1))
    assert count(db, Position) == 1  # the owner chose it

    assert client.post("/api/trading/automatic", headers=auth, json={"on": False}).json()["approval_required"] is True
    pos = db.scalar(select(Position))
    pos.status = "closed"  # free the pair (one trade per pair)
    db.commit()
    before = count(db, TradeIdea)
    fake.last_h1 = NOW.replace(minute=0) + timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=2))
    assert count(db, Position) == 1 and count(db, TradeIdea) == before + 1


def test_the_scheduler_never_switches_approval_off(client, auth, db, fake, monkeypatch):
    paper_with_strategy(client, auth, db)
    from app.system import cron
    monkeypatch.setattr(cron, "_authorised", lambda request: True)
    for _ in range(3):
        assert client.post("/api/cron/tick").status_code == 200
    db.expire_all()
    assert st.system_state(db).auto_approve is False
    assert count(db, Position) == 0 and count(db, PendingOrder) == 0


class LimitBuy(Strategy):  # like SLP: a limit order at a zone
    def prepare(self, df, p):
        return {"c": df["close"].to_numpy()}

    def signal(self, i, a, p):
        c = a["c"][i]
        return Signal(1, c - 0.0030, c + 0.0060, "test limit", entry=c - 0.0005, invalid_close=c - 0.0025)

    def order_window(self, t):
        return t, t + timedelta(hours=3)


def test_limit_order_strategies_also_wait_for_approval(client, auth, db, fake, monkeypatch):
    monkeypatch.setitem(STRATEGIES, "always", LimitBuy("always", "Limit buy", "1.0", "test", {}, warmup=10))
    paper_with_strategy(client, auth, db)
    run_cycle(db, NOW)
    assert count(db, PendingOrder) == 0 and count(db, Position) == 0 and count(db, TradeIdea) == 1


def test_only_the_owner_switch_can_set_automatic_trading():
    """Static guard: nothing in the app sets auto_approve except the owner's switch (ideas.set_automatic)."""
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    writers = []
    for f in root.rglob("*.py"):
        for n, line in enumerate(f.read_text().split("\n"), 1):
            if re.search(r"\.auto_approve(\s*,\s*[\w.]+)*\s*=(?!=)", line):
                writers.append(f"{f.relative_to(root)}:{n}")
    assert writers == ["trading/ideas.py:" + writers[0].split(":")[1]] and len(writers) == 1, writers
    routes = (root / "trading" / "routes.py").read_text()
    assert routes.count("set_automatic(") == 1
    for other in ("ai", "notify", "system"):  # chat, Telegram and scheduler code never call it
        for f in (root / other).rglob("*.py"):
            assert "set_automatic" not in f.read_text() and "/api/trading/automatic" not in f.read_text(), f


def test_find_me_a_trade_always_asks_even_with_automatic_on(client, auth, db, fake):
    paper_with_strategy(client, auth, db)
    client.post("/api/trading/automatic", headers=auth, json={"on": True, "confirm": "I want automatic trades"})
    client.post("/api/system/mode", headers=auth, json={"mode": "analysis_only"})
    from app.trading import ideas
    out = ideas.find_now(db, NOW, "owner@example.com")
    assert out["ideas"] and count(db, Position) == 0
