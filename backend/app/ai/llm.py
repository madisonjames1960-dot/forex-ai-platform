"""LLM access. One small interface, so the provider can change (Gemini now; Claude/OpenAI later).

Gemini REST: POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
with header x-goog-api-key. With function calling, Gemini 3+ requires the model's reply to be sent back
exactly as received (it carries "thought signatures"), so `raw_content` is kept untouched.

The API key is only read on the server and is never logged, returned, or put in prompts.
Every call is counted per UTC day and blocked above AI_DAILY_CALL_LIMIT, to stay inside the free tier.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.tenant import current_user_id
from app.db.models import AIUsage

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


class LLMError(Exception):
    """Message is safe to show to the user (never contains the key)."""


class LLMNotConfigured(LLMError):
    pass


@dataclass
class LLMResponse:
    text: str
    function_calls: list[dict] = field(default_factory=list)  # [{"name":..., "args": {...}}]
    raw_content: dict | None = None  # model turn to append to history verbatim
    input_tokens: int = 0
    output_tokens: int = 0


class LLMClient:
    name = "base"
    model = ""

    def generate(self, system: str, contents: list[dict], tools: list[dict] | None = None,
                 json_output: bool = False, temperature: float = 0.2) -> LLMResponse:
        raise NotImplementedError


class GeminiClient(LLMClient):
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout: float = 40.0, transport: httpx.BaseTransport | None = None):
        if not api_key:
            raise LLMNotConfigured("AI is not connected. Add GEMINI_API_KEY on the server.")
        self.model = model
        self._client = httpx.Client(base_url=GEMINI_BASE, timeout=timeout, transport=transport,
                                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})

    def generate(self, system, contents, tools=None, json_output=False, temperature=0.2,
                 timeout: float | None = None, low_media: bool = False):
        body: dict = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                      "generationConfig": {"temperature": temperature}}
        if low_media:  # video: about 100 tokens per second instead of about 300
            body["generationConfig"]["mediaResolution"] = "MEDIA_RESOLUTION_LOW"
        if json_output:
            body["generationConfig"]["responseMimeType"] = "application/json"
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]
        try:
            r = self._client.post(f"/models/{self.model}:generateContent", json=body,
                                  **({"timeout": timeout} if timeout else {}))
        except httpx.TimeoutException:
            raise LLMError("The AI took too long to answer.")
        except httpx.HTTPError:
            raise LLMError("Could not reach the AI service.")
        if r.status_code == 429:
            raise LLMError("AI free-tier limit reached. Try again later.")
        if r.status_code in (401, 403):
            raise LLMError("The AI key was rejected. Check GEMINI_API_KEY.")
        if r.status_code == 404:
            raise LLMError(f"AI model '{self.model}' was not found. Check GEMINI_MODEL.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            raise LLMError(f"AI error {r.status_code}: {msg}"[:300])
        data = r.json()
        cands = data.get("candidates") or []
        if not cands or not cands[0].get("content"):
            reason = (data.get("promptFeedback") or {}).get("blockReason") or (cands[0].get("finishReason") if cands else "")
            raise LLMError(f"The AI returned no answer ({reason or 'empty response'}).")
        content = cands[0]["content"]
        parts = content.get("parts") or []
        text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
        calls = [{"name": p["functionCall"]["name"], "args": p["functionCall"].get("args") or {}}
                 for p in parts if "functionCall" in p]
        usage = data.get("usageMetadata") or {}
        return LLMResponse(text, calls, content, int(usage.get("promptTokenCount", 0)),
                           int(usage.get("candidatesTokenCount", 0)))


_override: LLMClient | None = None


def set_client(client: LLMClient | None) -> None:
    """Tests inject a fake client here."""
    global _override
    _override = client


def configured() -> bool:
    return _override is not None or bool(get_settings().gemini_api_key)


def get_client() -> LLMClient:
    if _override is not None:
        return _override
    s = get_settings()
    return GeminiClient(s.gemini_api_key, s.gemini_model, s.ai_timeout_seconds)


def _today() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def _row(db: Session) -> AIUsage | None:
    return db.scalar(select(AIUsage).where(AIUsage.day == _today()))  # this user's row (see core.tenant)


def platform_calls_today(db: Session) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(AIUsage.calls), 0)).where(AIUsage.day == _today())
                         .execution_options(all_users=True)) or 0)


def user_limit(db: Session) -> int:
    """The owner shares the whole platform budget; everyone else has a smaller daily allowance."""
    from app.core.platform import is_owner, platform_settings
    lim = get_settings().ai_daily_call_limit
    if is_owner(db, current_user_id(db)):
        return lim
    return min(lim, platform_settings(db).ai_user_daily_limit)


def usage_today(db: Session) -> dict:
    row = _row(db)
    return {"calls": row.calls if row else 0, "limit": user_limit(db), "input_tokens": row.input_tokens if row else 0,
            "output_tokens": row.output_tokens if row else 0, "errors": row.errors if row else 0,
            "last_error": row.last_error if row else None,
            "platform_calls": platform_calls_today(db), "platform_limit": get_settings().ai_daily_call_limit}


def call(db: Session, system: str, contents: list[dict], tools=None, json_output=False, **opts) -> LLMResponse:
    """Budget-checked, counted call. opts (timeout, low_media) are passed only when given."""
    row = _row(db)
    if row is None:
        row = AIUsage(day=_today(), calls=0, input_tokens=0, output_tokens=0, errors=0)
        db.add(row)
        db.commit()
    if row.calls >= user_limit(db):
        raise LLMError("Your daily AI limit is used up. It resets at midnight UTC.")
    if platform_calls_today(db) >= get_settings().ai_daily_call_limit:
        raise LLMError("The platform's daily AI limit is used up (set by AI_DAILY_CALL_LIMIT). It resets at midnight UTC.")
    client = get_client()
    row.calls += 1
    db.commit()
    try:
        resp = client.generate(system, contents, tools, json_output, **{k: v for k, v in opts.items() if v})
    except LLMError as e:
        row.errors += 1
        row.last_error = str(e)[:500]
        db.commit()
        raise
    row.input_tokens += resp.input_tokens
    row.output_tokens += resp.output_tokens
    db.commit()
    return resp
