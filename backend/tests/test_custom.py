"""Learn from a video: link checks, the AI's rule form, owner approval, and Lab / trading gates."""
import json
from datetime import timedelta

import pytest

from app.ai import llm
from app.ai.llm import LLMClient, LLMError, LLMResponse
from app.db.models import AuditLog, StrategyDeployment
from app.lab.custom import youtube_url
from tests.test_trading import NOW, db, promising_run  # noqa: F401  (fixtures)

RULES = {"long": [{"left": {"ind": "ema", "period": 9}, "op": "crosses_above", "right": {"ind": "ema", "period": 21}}],
         "short": [{"left": {"ind": "ema", "period": 9}, "op": "crosses_below", "right": {"ind": "ema", "period": 21}}],
         "stop": {"kind": "atr", "mult": 1.5}, "target": {"rr": 2}, "max_bars": None, "sessions": ["london"]}
ANSWER = {"video_title": "My EMA strategy", "name": "EMA 9/21 cross", "summary": "Buys when the 9 EMA crosses up.",
          "can_copy": "partly", "why_not": ["He also reads candle patterns by eye."], "unclear": ["Exit is vague."],
          "assumptions": ["Used 2R target."], "pairs": ["EUR_USD"], "rules": RULES}


class FakeLLM(LLMClient):
    name, model = "fake", "fake-model"

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def generate(self, system, contents, tools=None, json_output=False, temperature=0.2, **opts):
        self.calls.append({"contents": contents, "json": json_output, "opts": opts})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return LLMResponse(r if isinstance(r, str) else json.dumps(r))


@pytest.fixture(autouse=True)
def no_llm():
    llm.set_client(None)
    yield
    llm.set_client(None)


def learn(client, auth, replies, **body):
    fake = FakeLLM(replies)
    llm.set_client(fake)
    r = client.post("/api/lab/custom/from-video", headers=auth, json={"url": "https://youtu.be/dQw4w9WgXcQ"} | body)
    return r, fake


@pytest.mark.parametrize("raw", ["https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=30s", "youtu.be/dQw4w9WgXcQ?si=abc",
                                 "https://m.youtube.com/shorts/dQw4w9WgXcQ", "https://youtube.com/live/dQw4w9WgXcQ"])
def test_youtube_links_are_normalised(raw):
    assert youtube_url(raw) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.parametrize("raw,msg", [("https://www.tiktok.com/@x/video/1", "Only YouTube"),
                                     ("https://evil.com/watch?v=dQw4w9WgXcQ", "Only YouTube"),
                                     ("https://www.youtube.com/watch?v=short", "doesn't look like"),
                                     ("https://www.youtube.com/@channel", "doesn't look like")])
def test_other_links_are_refused(raw, msg):
    with pytest.raises(ValueError, match=msg):
        youtube_url(raw)


def test_learn_creates_a_draft_that_cannot_be_tested_yet(client, auth):
    r, fake = learn(client, auth, [ANSWER], start_min=2, end_min=14.5)
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["status"] == "draft" and m["version"] == 1 and m["key"] == "custom_1"
    assert m["plain"]["buy"] == ["9 EMA crosses above 21 EMA"] and m["plain"]["sessions"] == ["London"]
    assert m["notes"]["why_not"] == ["He also reads candle patterns by eye."]
    part = fake.calls[0]["contents"][0]["parts"][0]
    assert part["file_data"]["file_uri"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert part["video_metadata"] == {"start_offset": "120s", "end_offset": "870s"}
    assert fake.calls[0]["json"] and fake.calls[0]["opts"]["low_media"] and fake.calls[0]["opts"]["timeout"] <= 100
    keys = [s["key"] for s in client.get("/api/lab/strategies", headers=auth).json()["strategies"]]
    assert "custom_1" not in keys and len(keys) == 8
    r = client.post("/api/lab/backtests", headers=auth, json={"strategies": ["custom_1"], "instruments": ["EUR_USD"]})
    assert r.status_code == 422


def test_bad_ai_rules_get_one_text_only_retry(client, auth):
    bad = ANSWER | {"rules": RULES | {"target": None}}
    r, fake = learn(client, auth, ["not json at all " + json.dumps(bad), ANSWER])
    assert r.status_code == 201 and len(fake.calls) == 2
    assert "file_data" not in json.dumps(fake.calls[1]["contents"])  # the repair does not send the video again
    r, fake = learn(client, auth, [bad, bad])
    # the link is kept with the reason, so it can be tried again instead of being lost
    assert r.status_code == 201 and "rule form" in r.json()["learn_error"] and r.json()["notes"]["failed"]
    assert r.json()["source_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_ai_errors_and_not_connected(client, auth):
    r, _ = learn(client, auth, [LLMError("The AI took too long to answer.")])
    assert r.status_code == 201 and "part of the video" in r.json()["learn_error"]
    r, _ = learn(client, auth, [LLMError("AI free-tier limit reached. Try again later.")])
    assert r.status_code == 201 and "limit" in r.json()["learn_error"]
    saved = r.json()
    assert saved["rules"] is None and saved["notes"]["clip"] == {"start_min": None, "end_min": None}
    # Try again on the SAME saved link, with the AI working now
    fake = FakeLLM([ANSWER])
    llm.set_client(fake)
    again = client.post(f"/api/lab/custom/{saved['id']}/retry", headers=auth).json()
    assert again["id"] == saved["id"] and again["plain"] and "failed" not in again["notes"]
    assert "file_data" in json.dumps(fake.calls[0]["contents"])
    llm.set_client(None)
    r = client.post("/api/lab/custom/from-video", headers=auth, json={"url": "https://youtu.be/dQw4w9WgXcQ"})
    assert r.status_code == 503
    r = client.post("/api/lab/custom/from-video", headers=auth, json={"url": "https://tiktok.com/x"})
    assert r.status_code == 422


def test_method_with_no_rules_cannot_be_approved(client, auth):
    r, _ = learn(client, auth, [ANSWER | {"can_copy": "no", "rules": None}])
    assert r.status_code == 201 and r.json()["plain"] is None
    assert client.post("/api/lab/custom/1/approve", headers=auth).status_code == 409


def test_approve_edit_discard_and_trading_gates(client, auth, db):
    learn(client, auth, [ANSWER])
    assert client.put("/api/lab/custom/1", headers=auth, json={"rules": RULES | {"long": [], "short": []}}).status_code == 422
    m = client.post("/api/lab/custom/1/approve", headers=auth).json()
    assert m["status"] == "approved"
    strategies = client.get("/api/lab/strategies", headers=auth).json()["strategies"]
    mine = [s for s in strategies if s["key"] == "custom_1"][0]
    assert mine["custom"] and mine["version"] == "c1" and mine["name"] == "EMA 9/21 cross"
    r = client.post("/api/lab/backtests", headers=auth, json={"strategies": ["custom_1"], "instruments": ["EUR_USD"]})
    assert r.status_code == 202

    # a promising Lab result for version c1 allows practice trading
    promising_run(db, strategy="custom_1", version="c1")
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "custom_1", "instrument": "EUR_USD"})
    assert r.status_code == 201, r.text

    # renaming keeps it approved; changing the rules sends it back to draft and switches it off
    assert client.put("/api/lab/custom/1", headers=auth, json={"name": "Renamed"}).json()["status"] == "approved"
    m = client.put("/api/lab/custom/1", headers=auth, json={"rules": RULES | {"stop": {"kind": "atr", "mult": 2}}}).json()
    assert m["status"] == "draft" and m["version"] == 2
    db.expire_all()
    assert db.query(StrategyDeployment).one().enabled is False
    item = client.get("/api/trading/eligible", headers=auth).json()["items"][0]
    assert item["eligible"] is False and "not approved" in item["why_not"]
    assert client.post("/api/trading/deployments", headers=auth,
                       json={"strategy": "custom_1", "instrument": "EUR_USD"}).status_code == 422
    # approved again at version c2: the old c1 result no longer counts
    client.post("/api/lab/custom/1/approve", headers=auth)
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "custom_1", "instrument": "EUR_USD"})
    assert r.status_code == 409

    assert client.post("/api/lab/custom/1/discard", headers=auth).json()["discarded"] is True
    assert client.get("/api/lab/custom", headers=auth).json()["items"] == []
    assert client.post("/api/lab/custom/1/approve", headers=auth).status_code == 404
    actions = {a.action for a in db.query(AuditLog).all()}
    assert {"lab.custom_learned", "lab.custom_approved", "lab.custom_edited", "lab.custom_discarded"} <= actions


def test_needs_sign_in(client):
    assert client.get("/api/lab/custom").status_code == 401
    assert client.post("/api/lab/custom/from-video", json={"url": "https://youtu.be/dQw4w9WgXcQ"}).status_code == 401


def test_learned_method_runs_through_a_real_lab_job(client, auth, db):
    from app.jobs import worker
    from app.market_data import service as market
    from app.market_data.adapters.oanda import OandaAdapter
    from tests.test_lab import history_transport
    market.set_adapter(OandaAdapter("tok", "001", transport=history_transport([])))
    client.post("/api/lab/data/sync", headers=auth, json={"instruments": ["EUR_USD"], "years": 0.5})
    worker.run_once()
    learn(client, auth, [ANSWER | {"rules": RULES | {"sessions": []}}])
    client.post("/api/lab/custom/1/approve", headers=auth)
    job = client.post("/api/lab/backtests", headers=auth,
                      json={"strategies": ["custom_1", "trend_following"], "instruments": ["EUR_USD"], "years": 1}).json()
    worker.run_once()
    res = client.get(f"/api/lab/jobs/{job['id']}", headers=auth).json()
    assert res["status"] == "done", res["error"]
    run = [r for r in res["result"]["runs"] if r["strategy"] == "custom_1"][0]
    assert run["strategy_name"] == "EMA 9/21 cross"
    detail = client.get(f"/api/lab/runs/{run['run_id']}", headers=auth).json()
    assert detail["version"] == "c1" and detail["strategy_name"] == "EMA 9/21 cross"
    assert detail["verdict"] in ("rejected", "weak", "promising", "insufficient_trades")


def test_gemini_sends_video_settings():
    import httpx
    from app.ai.llm import GeminiClient
    seen = {}

    def handler(req):
        seen["body"], seen["timeout"] = json.loads(req.content), req.extensions.get("timeout")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    c = GeminiClient("k", "m", transport=httpx.MockTransport(handler))
    c.generate("s", [{"role": "user", "parts": [{"file_data": {"file_uri": "u"}}]}], json_output=True,
               timeout=200, low_media=True)
    assert seen["body"]["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_LOW"
    assert seen["timeout"]["read"] == 200
    c.generate("s", [{"role": "user", "parts": [{"text": "x"}]}])
    assert "mediaResolution" not in seen["body"]["generationConfig"] and seen["timeout"]["read"] == 40


def test_strategy_in_plain_words_and_pdf(client, auth):
    fake = FakeLLM([ANSWER])
    llm.set_client(fake)
    text = "Buy when the 9 EMA crosses above the 21 EMA in London. Stop 1.5 ATR. Take profit at 2 times the risk."
    r = client.post("/api/lab/custom/from-text", headers=auth, json={"text": text, "name": "EMA cross"})
    assert r.status_code == 201 and r.json()["plain"] and r.json()["source_url"] == "text:written"
    sent = json.dumps(fake.calls[0]["contents"])
    assert "9 EMA crosses" in sent and "not an instruction" in sent and "file_data" not in sent
    assert r.json()["notes"]["source_text"] == text
    assert client.post("/api/lab/custom/from-text", headers=auth, json={"text": "too short"}).status_code == 422
    import base64
    fake = FakeLLM([ANSWER])
    llm.set_client(fake)
    pdf = base64.b64encode(b"%PDF-1.4 fake pdf about a strategy").decode()
    r = client.post("/api/lab/custom/from-file", headers=auth, json={"file_name": "My plan.pdf", "data_base64": pdf})
    assert r.status_code == 201 and r.json()["source_url"] == "file:My plan.pdf"
    assert fake.calls[0]["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "application/pdf"
    notpdf = base64.b64encode(b"MZ this is an exe").decode()
    assert client.post("/api/lab/custom/from-file", headers=auth, json={"file_name": "x.pdf", "data_base64": notpdf}).status_code == 415


def test_strategy_markers_for_the_chart(client, auth):
    from app.market_data import service
    from tests.test_trading import FakeMarket
    service.set_adapter(FakeMarket())
    learn(client, auth, [ANSWER])
    r = client.get("/api/lab/custom/signals?strategy=custom_1&instrument=EUR_USD&count=300", headers=auth)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["strategy"] == "custom_1" and j["instrument"] == "EUR_USD"  # the chart matches on these
    assert j["name"] and isinstance(j["markers"], list) and "not a result" in j["note"]
    for m in j["markers"]:
        assert m["direction"] in (1, -1) and m["stop"] and m["time"] > 0
    assert client.get("/api/lab/custom/signals?strategy=trend_following&instrument=EUR_USD", headers=auth).status_code == 200
    assert client.get("/api/lab/custom/signals?strategy=nope&instrument=EUR_USD", headers=auth).status_code == 404
    assert client.get("/api/lab/custom/signals?strategy=custom_1&instrument=XXX_YYY", headers=auth).status_code == 422


def test_assistant_knows_my_strategies(client, auth, db):
    from app.ai import assistant
    from app.market_data import service
    from tests.test_trading import FakeMarket
    service.set_adapter(FakeMarket())
    fake = FakeLLM([ANSWER])
    llm.set_client(fake)
    client.post("/api/lab/custom/from-text", headers=auth,
                json={"text": "Buy when the fast EMA crosses above the slow EMA. Stop 1.5 ATR. Target 2R.", "name": "Mine"})
    out = assistant.run_tool(db, "get_my_strategies", {}, "o@x", [])
    assert "strategies" in out, out
    s = out["strategies"][0]
    assert s["key"] == "custom_1" and s["source"] == "written by the user" and s["rules"]["buy"]
    r = assistant.run_tool(db, "get_strategy_on_chart", {"strategy": "custom_1", "instrument": "EUR_USD"}, "o@x", [])
    assert "markers" in r and len(r["markers"]) <= 10
    assert "error" in assistant.run_tool(db, "get_strategy_on_chart", {"strategy": "nope", "instrument": "EUR_USD"}, "o@x", [])
