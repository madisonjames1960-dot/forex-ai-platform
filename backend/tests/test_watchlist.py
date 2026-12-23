"""Opportunity watchlist: every strategy on every watched pair, explained; ready setups get the full trade check;
nothing is ever placed by the scanner."""
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.db.models import Decision, Opportunity, PendingOrder, Position, TradeIdea
from app.market_data.base import ProviderError
from app.strategies.library import STRATEGIES
from app.trading import watch
from app.trading.cycle import process_deployments, run_cycle
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401


def scan(db, now=NOW, force=True):
    from app.execution.broker import PaperBroker
    from app.trading.cycle import _quotes
    return watch.scan(db, PaperBroker(db, 0.2), _quotes(db)[0], now, force=force)


def test_scan_explains_every_strategy_on_every_watched_pair(client, auth, db, fake):
    out = scan(db)
    rows = db.scalars(select(Opportunity)).all()
    insts = watch.watched(db)
    keys = set(STRATEGIES)
    assert out["assessed"] == len(rows) == len(insts) * len(keys)
    for r in rows:
        assert r.summary
        if r.total and r.strategy != "always":  # the test-only strategy has no written rules
            assert r.score == round(100 * r.met / r.total)
            assert len(r.conditions) == r.total and all({"name", "met"} <= set(c) for c in r.conditions)
            assert r.market.get("label") and "timeframes" in r.market
    # nothing was traded or proposed by looking
    for model in (Decision, Position, TradeIdea, PendingOrder):
        assert db.scalar(select(func.count()).select_from(model)) == 0


def test_ready_setup_gets_the_full_trade_check_but_nothing_is_sent(client, auth, db, fake):
    allow_unknown_calendar(client, auth)
    scan(db)
    row = db.scalar(select(Opportunity).where(Opportunity.strategy == "always", Opportunity.instrument == "EUR_USD"))
    assert row.ready and row.direction == "buy" and row.check is not None
    c = row.check
    assert {"approved", "entry", "stop", "target", "units", "risk_usd", "risk_pct", "reason", "failed"} <= set(c)
    # not switched on, trading off: the check says so instead of trading
    names = {f["name"] for f in c["failed"]}
    assert not c["approved"] and ("Strategy switched on" in names or "Mode" in names)
    assert db.scalar(select(func.count()).select_from(Position)) == 0


def test_stale_data_is_named_not_judged(client, auth, db, fake, monkeypatch):
    def broken(*a, **k):
        raise ProviderError("provider down")
    monkeypatch.setattr(fake, "get_candles", broken)
    scan(db)
    rows = db.scalars(select(Opportunity)).all()
    assert rows and all(not r.data_ok and not r.ready for r in rows)
    assert all("not live" in r.data_note or "No prices" in r.data_note for r in rows)


def test_scan_runs_at_most_every_15_minutes_unless_asked(client, auth, db, fake):
    assert "assessed" in scan(db, force=False)
    assert scan(db, force=False) == {"skipped": "scanned recently"}
    assert "assessed" in scan(db, force=True)


def test_watchlist_api_lists_ready_first_and_explains_the_score(client, auth, db, fake):
    scan(db)
    body = client.get("/api/watchlist", headers=auth).json()
    items = body["items"]
    assert items and items[0]["ready"] and "not a chance of winning" in body["note"]
    scores = [i["score"] for i in items if not i["ready"] and i["data_ok"]]
    assert scores == sorted(scores, reverse=True)
    r = client.post("/api/watchlist/scan", headers=auth).json()
    assert r["assessed"] > 0


def test_switched_on_strategy_says_what_it_is_waiting_for(client, auth, db, fake):
    allow_unknown_calendar(client, auth)
    r = client.post("/api/trading/deployments", headers=auth,
                    json={"strategy": "trend_following", "instrument": "EUR_USD", "your_choice": True})
    assert r.status_code == 201, r.text
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    report: list = []
    from app.execution.broker import PaperBroker
    from app.trading.cycle import _quotes
    process_deployments(db, PaperBroker(db, 0.2), _quotes(db)[0], NOW, on_demand=True, report=report)
    mine = [x for x in report if x["strategy"] == "trend_following"]
    assert mine and "No setup this hour" not in mine[0]["result"]
    assert "condition" in mine[0]["result"].lower() or "setup" in mine[0]["result"].lower()
    row = db.scalar(select(Opportunity).where(Opportunity.strategy == "trend_following", Opportunity.instrument == "EUR_USD"))
    assert row is not None and row.summary == mine[0]["result"]


def test_cycle_keeps_working_and_fills_the_watchlist(client, auth, db, fake, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "cycle_runs_watchlist", True)
    run_cycle(db, NOW)
    assert db.scalar(select(func.count()).select_from(Opportunity)) > 0


def test_cycle_skips_the_watchlist_by_default(client, auth, db, fake):
    run_cycle(db, NOW)  # trading still runs; the explanation-only scan waits for "Scan now"
    assert db.scalar(select(func.count()).select_from(Opportunity)) == 0
