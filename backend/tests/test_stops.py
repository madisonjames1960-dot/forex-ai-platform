"""Phase D: the AI may only SUGGEST a safer stop; the user approves; plain-code rules decide. And the tutor can read
trade plans and trade memory (real closed trades only)."""
from datetime import timedelta

from sqlalchemy import select

from app.ai import assistant
from app.db.models import Position, StopSuggestion
from app.market_data.instruments import pip_size
from app.trading import stops
from app.trading.cycle import _quotes, run_cycle
from tests.test_plan import THIN
from tests.test_trading import NOW, db, fake, start_paper  # noqa: F401


def test_stop_rules():
    pip = 0.0001
    ok = stops.check_stop_move(1, 1.0980, 1.0990, 1.1000, pip)
    assert all(c["passed"] for c in ok)
    assert not stops.check_stop_move(1, 1.0980, 1.0970, 1.1000, pip)[0]["passed"]   # more risk on a buy
    assert not stops.check_stop_move(1, 1.0980, 1.0999, 1.1000, pip)[1]["passed"]   # 1 pip from price: too close
    assert all(c["passed"] for c in stops.check_stop_move(-1, 1.1020, 1.1010, 1.1000, pip))  # sell: down = less risk
    assert not stops.check_stop_move(-1, 1.1020, 1.1030, 1.1000, pip)[0]["passed"]
    assert not stops.check_stop_move(1, 1.0980, 1.0990, None, pip)[1]["passed"]      # no fresh price, no change


def _open_trade(client, auth, db):
    start_paper(client, auth, db, summary=THIN)
    run_cycle(db, NOW)
    return db.scalars(select(Position).where(Position.status == "open")).one()


def test_suggest_then_approve_moves_the_stop(client, auth, db, fake):
    pos = _open_trade(client, auth, db)
    quotes = _quotes(db)[0]
    bid = quotes[pos.instrument]["bid"]
    safer = round(bid - 5 * pip_size(pos.instrument), 5)
    riskier = round(float(pos.stop) - 5 * pip_size(pos.instrument), 5)
    actions: list = []
    r = assistant.run_tool(db, "suggest_stop_change", {"position_id": pos.id, "new_stop": riskier, "reason": "x"}, "o@x", actions)
    assert r["done"] is False and "less risk" in r["why"] and not actions
    r = assistant.run_tool(db, "suggest_stop_change", {"position_id": pos.id, "new_stop": safer, "reason": "lock in"}, "o@x", actions)
    assert r["done"] is True and actions == ["link:/trading|Review the stop change"]
    assert float(db.get(Position, pos.id).stop) != safer  # nothing changed yet
    items = client.get("/api/stop-suggestions", headers=auth).json()["items"]
    assert items[0]["status"] == "pending" and items[0]["new_stop"] == safer
    ok = client.post(f"/api/stop-suggestions/{items[0]['id']}/approve", headers=auth)
    assert ok.status_code == 200 and ok.json()["position"]["stop"] == safer
    again = client.post(f"/api/stop-suggestions/{items[0]['id']}/approve", headers=auth)
    assert again.status_code == 409  # a double tap does nothing


def test_reject_and_expiry(client, auth, db, fake):
    pos = _open_trade(client, auth, db)
    bid = _quotes(db)[0][pos.instrument]["bid"]
    pip = pip_size(pos.instrument)
    s1 = stops.suggest(db, pos.id, bid - 6 * pip, "a", _quotes(db)[0], NOW)
    s2 = stops.suggest(db, pos.id, bid - 5 * pip, "b", _quotes(db)[0], NOW)
    db.refresh(s1)
    assert s1.status == "expired" and "newer" in s1.note  # only one suggestion per trade waits at a time
    assert client.post(f"/api/stop-suggestions/{s2.id}/reject", headers=auth).json()["suggestion"]["status"] == "rejected"
    s3 = stops.suggest(db, pos.id, bid - 5 * pip, "c", _quotes(db)[0], NOW - timedelta(hours=2))
    r = client.post(f"/api/stop-suggestions/{s3.id}/approve", headers=auth)
    assert r.status_code == 409 and "expired" in r.json()["detail"]


def test_ai_has_no_way_to_approve_or_change_risk():
    names = {t["name"] for t in assistant.TOOLS}
    assert "suggest_stop_change" in names
    for bad in ("approve_stop_change", "move_stop", "approve_trade", "update_risk_settings", "real_unproven", "live_unlock"):
        assert bad not in names


def test_tutor_reads_plans_and_memory(client, auth, db, fake):
    pos = _open_trade(client, auth, db)
    plans = assistant.run_tool(db, "get_trade_plans", {}, "o@x", [])
    assert plans["plans"][0]["verdict"] == "PRACTICE ONLY" and plans["plans"][0]["confidence"]["level"] == "low"
    assert client.post(f"/api/trading/positions/{pos.id}/close", headers=auth, json={"confirm": True}).status_code == 200
    mem = assistant.run_tool(db, "get_trade_memory", {}, "o@x", [])
    assert mem["by_source"]["paper"]["trades"] == 1 and "PRACTICE ONLY" in mem["by_source"]["paper"]["by_plan_verdict"]
    assert mem["recent"][0]["position_id"] == pos.id and mem["recent"][0]["source"] == "paper"
    assert "real closed trades only" in mem["note"]
    assert db.scalar(select(StopSuggestion.id)) is None
