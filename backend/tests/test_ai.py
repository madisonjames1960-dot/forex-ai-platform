"""AI layer: Gemini adapter, call budget, decision agent (veto / advisory / errors), assistant limits, research."""
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.ai import assistant, decision_agent, llm, research
from app.ai.llm import GeminiClient, LLMClient, LLMError, LLMResponse
from app.core.config import get_settings
from app.db.models import AuditLog, Decision, Position
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, db, fake, start_paper  # noqa: F401  (fixtures)


class FakeLLM(LLMClient):
    name, model = "fake", "fake-model"

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def generate(self, system, contents, tools=None, json_output=False, temperature=0.2):
        self.calls.append({"system": system, "contents": contents, "tools": tools, "json": json_output})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture(autouse=True)
def no_llm():
    llm.set_client(None)
    yield
    llm.set_client(None)


def verdict(decision="APPROVE", **kw):
    return LLMResponse(json.dumps({"decision": decision, "confidence": 0.7, "reasoning": "Test reasoning.",
                                   "evidence_for": ["a"], "evidence_against": [], "invalidation": "x", "missing_data": []} | kw))


# ---------------- Gemini adapter ----------------

def test_gemini_request_shape_and_parsing():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["key"], seen["body"] = str(req.url), req.headers["x-goog-api-key"], json.loads(req.content)
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [
            {"text": "thinking...", "thought": True}, {"text": "Hello"},
            {"functionCall": {"name": "get_account", "args": {}}, "thoughtSignature": "SIG-A"}]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 3}})

    c = GeminiClient("secret-key", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler))
    r = c.generate("sys", [{"role": "user", "parts": [{"text": "hi"}]}], tools=[{"name": "get_account"}], json_output=True)
    assert seen["url"].endswith("/v1beta/models/gemini-3.1-flash-lite:generateContent")
    assert seen["key"] == "secret-key" and "secret-key" not in seen["url"]
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"
    assert seen["body"]["tools"][0]["functionDeclarations"][0]["name"] == "get_account"
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert r.text == "Hello" and r.function_calls == [{"name": "get_account", "args": {}}]
    assert r.raw_content["parts"][2]["thoughtSignature"] == "SIG-A" and r.input_tokens == 12


@pytest.mark.parametrize("status, text", [(429, "free-tier limit"), (403, "key was rejected"), (404, "not found"), (500, "AI error 500")])
def test_gemini_errors_are_clear(status, text):
    c = GeminiClient("k", "m", transport=httpx.MockTransport(lambda r: httpx.Response(status, json={"error": {"message": "x"}})))
    with pytest.raises(LLMError, match=text):
        c.generate("s", [])


def test_no_key_means_not_configured():
    assert not llm.configured()
    with pytest.raises(llm.LLMNotConfigured):
        GeminiClient("", "m")


def test_daily_call_cap(db):
    s = get_settings()
    old = s.ai_daily_call_limit
    s.ai_daily_call_limit = 2
    try:
        llm.set_client(FakeLLM([LLMResponse("a"), LLMResponse("b"), LLMResponse("c")]))
        llm.call(db, "s", [])
        llm.call(db, "s", [])
        with pytest.raises(LLMError, match="daily AI limit"):
            llm.call(db, "s", [])
        assert llm.usage_today(db)["calls"] == 2
    finally:
        s.ai_daily_call_limit = old


# ---------------- decision agent ----------------

def test_agent_parses_valid_and_rejects_invalid(db):
    llm.set_client(FakeLLM([verdict("wait"), LLMResponse("```json\n" + verdict("REJECT").text + "\n```"),
                            LLMResponse("I think buy!"), verdict("MAYBE"), verdict(confidence=3)]))
    assert decision_agent.review(db, {})[0] == "WAIT"
    assert decision_agent.review(db, {})[0] == "REJECT"
    for _ in range(3):
        d, rec = decision_agent.review(db, {})
        assert d == "ERROR" and "not valid" in rec["error"]


def set_ai_mode(client, auth, mode):
    dep = client.get("/api/trading/overview", headers=auth).json()["deployments"][0]
    assert client.post(f"/api/trading/deployments/{dep['id']}/ai-review", headers=auth, json={"ai_review": mode}).status_code == 200


def test_veto_reject_blocks_trade_and_is_journaled(client, auth, db, fake):
    start_paper(client, auth, db)
    set_ai_mode(client, auth, "veto")
    fake_llm = FakeLLM([verdict("REJECT", reasoning="Daily trend disagrees.")])
    llm.set_client(fake_llm)
    run_cycle(db, NOW)
    assert db.scalar(select(func.count()).select_from(Position)) == 0
    d = db.scalars(select(Decision)).one()
    assert d.outcome == "ai_rejected" and d.ai_decision == "REJECT" and "Daily trend disagrees" in d.reason
    ctx = json.loads(fake_llm.calls[0]["contents"][0]["parts"][0]["text"].split("\n", 1)[1])
    assert ctx["signal"]["instrument"] == "EUR_USD" and ctx["risk_engine"]["approved"] is True
    assert "api_key" not in json.dumps(ctx).lower()


def test_veto_without_ai_waits(client, auth, db, fake):
    start_paper(client, auth, db)
    set_ai_mode(client, auth, "veto")
    run_cycle(db, NOW)  # no AI configured
    d = db.scalars(select(Decision)).one()
    assert d.outcome == "ai_wait" and d.ai_decision == "ERROR"
    assert db.scalar(select(func.count()).select_from(Position)) == 0


def test_advisory_records_but_does_not_block(client, auth, db, fake):
    start_paper(client, auth, db)  # default ai_review = advisory
    llm.set_client(FakeLLM([verdict("REJECT")]))
    run_cycle(db, NOW)
    d = db.scalars(select(Decision)).one()
    assert d.outcome == "approved" and d.ai_decision == "REJECT" and "AI (advisory): REJECT" in d.reason
    assert db.scalar(select(func.count()).select_from(Position)) == 1


def test_ai_not_called_when_risk_engine_rejects(client, auth, db, fake):
    start_paper(client, auth, db)
    set_ai_mode(client, auth, "veto")
    client.post("/api/system/emergency-stop", headers=auth, json={"on": True})
    f = FakeLLM([])
    llm.set_client(f)
    run_cycle(db, NOW)
    assert f.calls == [] and db.scalars(select(Decision)).one().outcome == "rejected"


def test_ai_approve_cannot_change_trade(client, auth, db, fake):
    start_paper(client, auth, db)
    set_ai_mode(client, auth, "veto")
    llm.set_client(FakeLLM([verdict("APPROVE", stop=1.0, units=999999)]))  # extra fields are ignored
    run_cycle(db, NOW)
    p = db.scalars(select(Position)).one()
    assert float(p.stop) == pytest.approx(1.1 - 0.0020) and p.units < 999999


# ---------------- assistant ----------------

def test_assistant_has_no_dangerous_tools():
    names = {t["name"] for t in assistant.TOOLS}
    for bad in ("place_order", "close_position", "release_emergency_stop", "set_mode", "enable_new_trades", "update_risk_settings"):
        assert bad not in names
    assert {"pause_new_trades", "activate_emergency_stop"} <= names


def test_commands_work_without_ai(client, auth, db):
    r = client.post("/api/chat", headers=auth, json={"text": "/status"}).json()["reply"]
    assert "Mode: analysis only" in r["content"] and r["source"] == "command"
    r = client.post("/api/chat", headers=auth, json={"text": "/stop"}).json()["reply"]
    assert r["actions"] == ["Emergency stop ON"] and st.system_state(db).emergency_stop
    r = client.post("/api/chat", headers=auth, json={"text": "how am I doing?"}).json()["reply"]
    assert "couldn't answer" in r["content"] and "/briefing" in r["content"]
    assert len(client.get("/api/chat", headers=auth).json()["messages"]) == 6


def test_function_calling_loop_keeps_thought_signature(client, auth, db):
    requests = []
    replies = [
        {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "get_account", "args": {}}, "thoughtSignature": "SIG-1"}]}}]},
        {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "pause_new_trades", "args": {"reason": "user asked"}}, "thoughtSignature": "SIG-2"}]}}]},
        {"candidates": [{"content": {"role": "model", "parts": [{"text": "Your balance is $10,000. New trades are paused."}]}}]},
    ]

    def handler(req):
        requests.append(json.loads(req.content))
        return httpx.Response(200, json=replies[len(requests) - 1])

    llm.set_client(GeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler)))
    st.system_state(db).mode = "paper"
    st.system_state(db).new_trades_enabled = True
    st.system_state(db).auto_approve = True
    db.commit()
    r = client.post("/api/chat", headers=auth, json={"text": "What's my balance? Then pause new trades."}).json()["reply"]
    assert r["content"].startswith("Your balance") and r["tools_used"] == ["get_account", "pause_new_trades"]
    assert r["actions"] == ["Paused new trades"]
    second = requests[1]["contents"]
    assert second[-2]["parts"][0]["thoughtSignature"] == "SIG-1"  # model turn sent back unchanged
    assert second[-1]["parts"][0]["functionResponse"]["name"] == "get_account"
    assert second[-1]["parts"][0]["functionResponse"]["response"]["balance"] == 10000.0
    db.expire_all()
    assert st.system_state(db).new_trades_enabled is False
    assert db.scalar(select(AuditLog).where(AuditLog.actor.like("assistant%"))) is not None


def test_unknown_tool_is_refused(db):
    out = assistant.run_tool(db, "place_order", {"units": 100000}, "me", [])
    assert "no such ability" in out["error"]


# ---------------- research ----------------

def test_research_findings_from_data(db):
    for k in range(10):
        db.add(Position(client_order_id=f"r{k}", strategy="breakout", version="1.0", instrument="GBP_USD", direction=1,
                        units=1000, entry_price=1.2, stop=1.19, target=1.22, risk_usd=10, entry_spread=0.0001, reason="t",
                        status="closed", opened_at=NOW.replace(hour=3) + timedelta(days=k), checked_until=NOW,
                        closed_at=NOW + timedelta(days=k, hours=2), exit_price=1.19, exit_reason="stop", pnl_usd=-10, r=-1.0,
                        cost_usd=1))
    db.commit()
    f = research.findings(db)
    titles = " | ".join(x["title"] for x in f)
    assert "Not enough paper trades" in titles and "weak in Asian (00-07 UTC)" in titles and "weak in GBP/USD" in titles


def test_research_and_ai_endpoints(client, auth):
    assert client.get("/api/ai/status", headers=auth).json()["configured"] is False
    assert client.post("/api/ai/test", headers=auth).status_code == 503
    r = client.post("/api/research", headers=auth).json()
    assert r["summary"] is None and r["findings"]
    assert len(client.get("/api/research", headers=auth).json()["reports"]) == 1


# ---------------- brokers in chat ----------------

def test_assistant_explains_brokers_and_opens_the_form_without_keys(client, auth, db):
    names = {t["name"] for t in assistant.TOOLS}
    assert {"get_broker_options", "get_add_broker_link"} <= names
    out = assistant.run_tool(db, "get_broker_options", {}, "me", [])
    by = {b["broker"]: b for b in out["brokers"]}
    assert by["capital"]["available_here"] and by["oanda"]["available_here"] and not by["metaapi"]["available_here"]
    actions = []
    assert assistant.run_tool(db, "get_add_broker_link", {"broker": "capital"}, "me", actions)["done"] is True
    assert actions == ["link:/settings?add=capital|Add a Capital.com account"]
    assert assistant.run_tool(db, "get_add_broker_link", {"broker": "metaapi"}, "me", [])["done"] is False
    assert "NEVER ask for" in assistant.SYSTEM


def test_pasted_key_is_hidden_and_never_sent_to_the_ai(client, auth, db):
    fake_llm = FakeLLM([])
    llm.set_client(fake_llm)
    key = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6-77889900aabbccdd"
    r = client.post("/api/chat", headers=auth, json={"text": f"here is my oanda api token {key} please add it"}).json()["reply"]
    assert "hid it" in r["content"] and fake_llm.calls == []
    msgs = client.get("/api/chat", headers=auth).json()["messages"]
    assert all(key not in m["content"] for m in msgs) and "[hidden]" in msgs[0]["content"]
    assert not assistant.looks_like_secret("What is the EUR_USD trend today?")
    assert not assistant.looks_like_secret("How do I make an API key at Capital.com?")


# ---------------- tutor: busy models ----------------

def _gemini(statuses):
    """Fake Gemini: each model answers with the given status (200 = a normal answer)."""
    seen = []

    def handler(req):
        m = req.url.path.split("/models/")[1].split(":")[0]
        seen.append(m)
        st_ = statuses.get(m, 503)
        if st_ == 200:
            return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": f"answer from {m}"}]}}]})
        return httpx.Response(st_, json={"error": {"message": "This model is currently experiencing high demand."}})
    return handler, seen


@pytest.fixture
def clean_health():
    llm._health.clear()
    yield
    llm._health.clear()


def test_tutor_moves_to_the_next_model_when_one_is_busy(clean_health):
    handler, seen = _gemini({"gemini-3.1-flash-lite": 503, "gemini-3.5-flash-lite": 404, "gemini-3.5-flash": 200})
    c = llm.FallbackGeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    r = c.generate("s", [{"role": "user", "parts": [{"text": "hi"}]}])
    assert r.text == "answer from gemini-3.5-flash" and c.model == "gemini-3.5-flash"
    assert seen == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
    # next question skips the busy and retired models at once
    handler2, seen2 = _gemini({"gemini-3.5-flash": 200})
    c2 = llm.FallbackGeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler2), sleep=lambda s: None)
    assert c2.generate("s", [{"role": "user", "parts": [{"text": "hi"}]}]).text == "answer from gemini-3.5-flash"
    assert seen2 == ["gemini-3.5-flash"]


def test_tutor_all_busy_waits_once_then_gives_a_plain_message(clean_health):
    handler, seen = _gemini({})
    waits = []
    c = llm.FallbackGeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler), sleep=waits.append)
    with pytest.raises(LLMError) as e:
        c.generate("s", [{"role": "user", "parts": [{"text": "hi"}]}])
    assert waits == [2.0] and len(seen) == 2 * len(c.models)
    assert "very busy" in str(e.value) and "503" not in str(e.value)


def test_tutor_bad_key_stops_at_once(clean_health):
    handler, seen = _gemini({"gemini-3.1-flash-lite": 401})
    c = llm.FallbackGeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(LLMError):
        c.generate("s", [{"role": "user", "parts": [{"text": "hi"}]}])
    assert seen == ["gemini-3.1-flash-lite"]


def test_chat_uses_fallback_but_trade_reviews_do_not(client, auth, db, monkeypatch, clean_health):
    """Only the tutor moves between models; the trade reviewer keeps its one configured model."""
    handler, seen = _gemini({"gemini-3.1-flash-lite": 503, "gemini-3.5-flash-lite": 200})
    real = llm.GeminiClient.__init__
    monkeypatch.setattr(llm.GeminiClient, "__init__",
                        lambda self, key, model, timeout=40.0, transport=None: real(self, key, model, timeout, httpx.MockTransport(handler)))
    monkeypatch.setattr(get_settings(), "gemini_api_key", "k")
    monkeypatch.setattr(get_settings(), "gemini_model", "gemini-3.1-flash-lite")
    r = client.post("/api/chat", headers=auth, json={"text": "What is a pip?"}).json()["reply"]
    assert r["content"] == "answer from gemini-3.5-flash-lite"
    seen.clear()
    with pytest.raises(LLMError):
        llm.call(db, "s", [{"role": "user", "parts": [{"text": "x"}]}], json_output=True)  # the decision agent's way
    assert seen == ["gemini-3.1-flash-lite"]


def test_video_keeps_its_settings_across_backup_models(clean_health):
    """The video step uses backup models too, and each one gets the long video time limit and low media resolution
    (before, the backup client dropped both and cut every model off at 30 seconds)."""
    bodies, timeouts = [], []

    def handler(req):
        m = req.url.path.split("/")[-1].split(":")[0]
        bodies.append((m, json.loads(req.content)))
        timeouts.append(req.extensions.get("timeout", {}).get("read"))
        if m == "gemini-3.1-flash-lite":
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": "{}"}]}}]})
    c = llm.FallbackGeminiClient("k", "gemini-3.1-flash-lite", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    c.generate("s", [{"role": "user", "parts": [{"file_data": {"file_uri": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}}]}],
               json_output=True, timeout=95.0, low_media=True)
    assert [m for m, _ in bodies] == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
    assert all(b["generationConfig"].get("mediaResolution") == "MEDIA_RESOLUTION_LOW" for _, b in bodies)
    assert timeouts[0] and timeouts[0] > 60  # far longer than the 30-second chat limit
