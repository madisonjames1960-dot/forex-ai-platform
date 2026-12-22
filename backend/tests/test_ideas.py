""""Ask me first": "I want to trade today" finds trades from Lab-passed strategies with every risk check, and each
one waits for the user's Approve or Reject. Nothing is placed without that tap, every check runs again at the tap,
and the chat AI has no way to approve."""
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.db.models import Decision, NotificationLog, Position, TradeIdea
from app.notify import service as notify
from app.trading import ideas
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401


def deploy(client, auth, db):
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)


def positions(db):
    return db.scalar(select(func.count()).select_from(Position))


def test_find_now_proposes_and_places_nothing_until_approved(client, auth, db, fake):
    deploy(client, auth, db)  # trading itself stays off: only the user's tap can place
    res = ideas.find_now(db, NOW, "owner@example.com")
    assert res["ok"] and len(res["ideas"]) == 1 and not res["no_trade"]
    i = res["ideas"][0]
    assert i["side"] == "Buy" and i["pair"] == "EUR/USD" and i["status"] == "pending" and i["lots"] > 0
    assert positions(db) == 0
    assert st.system_state(db).ask_until == ideas.ALWAYS  # no end time: it never turns into automatic trading
    assert db.scalar(select(Decision.outcome).order_by(Decision.id.desc())) == "proposed"
    # asking again in the same hour finds the same idea, not a second one
    again = ideas.find_now(db, NOW + timedelta(minutes=1), "owner@example.com")
    assert db.scalar(select(func.count()).select_from(TradeIdea)) == 1 and "Already found" in again["checked"][0]["result"]

    idea = db.get(TradeIdea, i["id"])
    pos = ideas.approve(db, idea, NOW + timedelta(minutes=2), "owner@example.com")
    assert pos.status == "open" and pos.broker == "paper" and idea.status == "approved" and idea.position_id == pos.id
    assert positions(db) == 1
    with pytest.raises(ideas.IdeaError):  # a second tap places nothing more
        ideas.approve(db, idea, NOW + timedelta(minutes=3), "owner@example.com")
    assert positions(db) == 1


def test_while_asking_the_cycle_proposes_instead_of_trading(client, auth, db, fake):
    deploy(client, auth, db)
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})  # automatic trading on...
    ideas.start_window(db, NOW - timedelta(minutes=5), "owner@example.com")  # ...but the user asked to approve each one
    t0 = NOW
    run_cycle(db, NOW)
    assert positions(db) == 0
    idea = db.scalar(select(TradeIdea))
    assert idea.status == "pending"
    from datetime import datetime, timezone
    notify.after_cycle(db, datetime.now(timezone.utc) - timedelta(minutes=1))
    log = db.scalar(select(NotificationLog).where(NotificationLog.key.like("idea:%")))
    assert log.title == "Approve or reject: Buy EUR/USD" and "Nothing is placed until you tap Approve" in log.body
    assert t0


def test_reject_expiry_and_price_moves_place_nothing(client, auth, db, fake):
    deploy(client, auth, db)
    idea = db.get(TradeIdea, ideas.find_now(db, NOW, "o")["ideas"][0]["id"])
    ideas.reject(db, idea, NOW, "o")
    assert idea.status == "rejected"
    with pytest.raises(ideas.IdeaError):
        ideas.approve(db, idea, NOW, "o")

    later = NOW + timedelta(hours=1)
    fake.last_h1 = fake.last_h1 + timedelta(hours=1)
    idea2 = db.get(TradeIdea, ideas.find_now(db, later, "o")["ideas"][0]["id"])
    with pytest.raises(ideas.IdeaError) as e:
        ideas.approve(db, idea2, later + timedelta(minutes=ideas.IDEA_MINUTES + 1), "o")
    assert "expired" in str(e.value) and idea2.status == "expired"

    later2 = later + timedelta(hours=1)
    fake.last_h1 = fake.last_h1 + timedelta(hours=1)
    idea3 = db.get(TradeIdea, ideas.find_now(db, later2, "o")["ideas"][0]["id"])
    fake.bid, fake.ask = fake.bid + 0.0010, fake.ask + 0.0010  # 10 pips higher: past a quarter of the 20-pip stop
    from app.market_data import service
    service.clear_quote_cache()
    with pytest.raises(ideas.IdeaError) as e:
        ideas.approve(db, idea3, later2 + timedelta(minutes=1), "o")
    assert "moved too far" in str(e.value)
    assert positions(db) == 0


def test_emergency_stop_blocks_search_and_approval(client, auth, db, fake):
    deploy(client, auth, db)
    idea = db.get(TradeIdea, ideas.find_now(db, NOW, "o")["ideas"][0]["id"])
    s = st.system_state(db)
    s.emergency_stop = True
    db.commit()
    with pytest.raises(ideas.IdeaError) as e:
        ideas.approve(db, idea, NOW + timedelta(minutes=1), "o")
    assert "emergency stop" in str(e.value)
    assert ideas.find_now(db, NOW, "o")["ok"] is False
    assert positions(db) == 0


def test_a_safety_check_at_approval_still_says_no(client, auth, db, fake):
    deploy(client, auth, db)
    idea = db.get(TradeIdea, ideas.find_now(db, NOW, "o")["ideas"][0]["id"])
    # a loss limit is passed between finding and approving
    db.add(Position(client_order_id="x-loss", simulated=True, broker="paper", strategy="always", version="1.0",
                    instrument="EUR_USD", direction=1, units=1000, entry_price=1.1, stop=1.09, target=None, risk_usd=10,
                    entry_spread=0.0001, reason="", status="closed", opened_at=NOW - timedelta(minutes=30),
                    checked_until=NOW, closed_at=NOW - timedelta(minutes=10), exit_price=1.0, exit_reason="stop", pnl_usd=-5000))
    db.commit()
    with pytest.raises(ideas.IdeaError) as e:
        ideas.approve(db, idea, NOW + timedelta(minutes=1), "o")
    assert "safety check" in str(e.value) and idea.status == "failed"
    assert db.scalar(select(func.count()).select_from(Position).where(Position.status == "open")) == 0


def test_signals_mode_approval_sends_a_signal(client, auth, db, fake):
    deploy(client, auth, db)
    assert client.put("/api/signals/balance", headers=auth, json={"balance": 1000}).status_code == 200
    assert client.post("/api/system/broker", headers=auth, json={"broker": "signals"}).status_code == 200
    paper_before = float(st.paper_account(db).balance)
    i = ideas.find_now(db, NOW, "o")["ideas"][0]
    assert i["signals"] and i["units"] % 1000 == 0
    pos = ideas.approve(db, db.get(TradeIdea, i["id"]), NOW + timedelta(minutes=1), "o")
    assert pos.broker == "signals" and float(st.paper_account(db).balance) == paper_before


def test_approve_and_reject_over_http(client, auth, db, fake):
    deploy(client, auth, db)
    i = ideas.find_now(db, NOW, "o")["ideas"][0]
    from datetime import datetime, timezone
    row = db.get(TradeIdea, i["id"])
    row.expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)  # the test clock is in the past; the API uses now
    db.commit()
    out = client.get("/api/trade-ideas", headers=auth).json()
    assert out["items"][0]["id"] == i["id"] and out["asking"] and out["approval_required"]
    assert client.post("/api/trade-ideas/999/approve", headers=auth, json={}).status_code == 404
    assert client.post(f"/api/trade-ideas/{i['id']}/reject", headers=auth).json()["idea"]["status"] == "rejected"
    assert client.post(f"/api/trade-ideas/{i['id']}/approve", headers=auth, json={}).status_code == 409
    assert client.post("/api/trade-ideas/stop", headers=auth).json() == {"asking": False}
    assert st.system_state(db).ask_until is None


def test_chat_trade_request_works_without_the_ai_and_cannot_approve(client, auth, db, fake):
    from app.ai import assistant
    assert assistant._wants_to_trade("I want to trade today")
    assert assistant._wants_to_trade("find me a trade")
    assert not assistant._wants_to_trade("how do I trade gold?")
    deploy(client, auth, db)
    r = client.post("/api/chat", headers=auth, json={"text": "I want to trade today"}).json()["reply"]
    assert r["source"] == "command" and ("No trade right now" in r["content"] or "I found" in r["content"])
    assert positions(db) == 0
    names = {t["name"] for t in assistant.TOOLS}
    assert not any("approve" in n or "place" in n for n in names)  # only a person's tap approves


def test_his_exact_signal_requests_go_to_the_trade_finder(client, auth, db, fake):
    """From the live chat: these were answered "I cannot give signals". They now run the trade search."""
    promising_run(db, verdict="rejected")
    promising_run(db, strategy="always", inst="GBP_USD", verdict="insufficient_trades")
    s = st.system_state(db)
    s.emergency_stop = True
    db.commit()
    for text in ("can you take a trade while i approve  ? or just send me the signaal here",
                 "i ask again can you give signal here in the chat"):
        r = client.post("/api/chat", headers=auth, json={"text": text}).json()["reply"]
        assert r["source"] == "command", text
        c = r["content"]
        assert "No signal right now" in c and "passed the Lab" in c and "1 rejected" in c and "1 not enough trades" in c
        assert "emergency stop is on" in c and "Release the emergency stop?" in c
        assert "cannot" not in c.lower()
    assert positions(db) == 0 and st.system_state(db).ask_until is None  # nothing started while blocked
    # explanations still go to the tutor
    from app.ai import assistant
    for q in ("what is a signal?", "how do I trade gold?", "so to try demo trade today how do i do it"):
        assert not assistant._wants_to_trade(q)


def test_promising_but_switched_off_says_which_to_switch_on(client, auth, db, fake):
    promising_run(db)
    out = ideas.find_now(db, NOW, "o")
    assert not out["ok"] and "always on EUR/USD" in out["why"] and "switched on" in out["why"]
