"""AI Trade Decision Agent.

Runs only AFTER a strategy signal has passed the independent risk engine. It reads the evidence and answers
APPROVE, REJECT or WAIT with reasons. It can only stop a trade, never create, enlarge or change one:
prices, size, stop and target are fixed before it is asked, and its output has no fields for them.

Anything other than a valid, well-formed answer (bad JSON, unknown decision, AI error, limit reached)
is treated as WAIT when the strategy is in 'veto' mode.
"""
import json
import re

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.ai import llm

SYSTEM = """You are the trade review agent of a Forex platform. A rule-based strategy produced a signal and an
independent risk engine already approved its size and limits. Your only job: decide whether the evidence
supports taking this trade NOW.

Rules:
- Use ONLY the data provided. Never invent prices, news, levels or statistics. If something you need is missing, say so.
- You cannot change entry, stop, target, size or any risk setting. Do not suggest new numbers.
- Indicators are supporting evidence, not guarantees. No one can reliably predict the market.
- Prefer WAIT when evidence is mixed, when timeframes disagree, or when news or data quality is a concern.
- REJECT when the evidence clearly argues against the trade.
- The "reasoning" is shown to the owner, who is new to forex: write it like a patient mentor, with simple words.
  Its "confidence" is your opinion, not a measured probability; it is never shown as a statistic.
- Answer with JSON only, exactly in this shape:
{"decision": "APPROVE" | "REJECT" | "WAIT",
 "confidence": number between 0 and 1,
 "reasoning": "2-4 short sentences in everyday English a beginner understands (no jargon; explain any trading word)",
 "evidence_for": ["..."], "evidence_against": ["..."],
 "invalidation": "what would prove this trade idea wrong",
 "missing_data": ["..."]}"""


class AIVerdict(BaseModel):
    decision: str
    confidence: float = Field(ge=0, le=1)
    reasoning: str = Field(min_length=1, max_length=1500)
    evidence_for: list[str] = Field(default_factory=list, max_length=10)
    evidence_against: list[str] = Field(default_factory=list, max_length=10)
    invalidation: str = Field(default="", max_length=600)
    missing_data: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("decision")
    @classmethod
    def _d(cls, v):
        v = str(v).strip().upper()
        if v not in ("APPROVE", "REJECT", "WAIT"):
            raise ValueError("decision must be APPROVE, REJECT or WAIT")
        return v


def _parse(text: str) -> AIVerdict:
    t = text.strip()
    m = re.search(r"\{.*\}", t, re.S)  # tolerate code fences around the JSON
    if not m:
        raise ValueError("no JSON object in the answer")
    return AIVerdict.model_validate(json.loads(m.group(0)))


def build_context(signal: dict, analysis: dict | None, risk: dict, account: dict, events: dict,
                  lab: dict | None, open_positions: list) -> dict:
    """Only facts from the platform go to the AI. No keys, no personal data."""
    tfs = {}
    for tf, a in (analysis or {}).get("timeframes", {}).items():
        if a.get("ok"):
            tfs[tf] = {k: a.get(k) for k in ("bias", "rsi", "atr_pips", "macd_cross", "break_of_structure")} | {
                "regime": a.get("regime", {}).get("regime"), "adx": a.get("regime", {}).get("adx"),
                "structure": a.get("structure", {}).get("trend"), "volatility": a.get("volatility", {}).get("state"),
                "nearest_support": (a.get("support") or {}).get("mid"), "nearest_resistance": (a.get("resistance") or {}).get("mid")}
    return {
        "signal": signal,
        "risk_engine": risk,
        "analysis": {"alignment": (analysis or {}).get("alignment"), "timeframes": tfs,
                     "conditions": [c for c in (analysis or {}).get("conditions", {}).get("checks", []) if c["status"] != "pass"]},
        "news": {"calendar_connected": events.get("known"), "blocking": events.get("blocking"), "next": events.get("next")},
        "account": {k: account.get(k) for k in ("equity", "today_pnl", "drawdown_pct", "open_positions")},
        "open_positions": open_positions,
        "lab_validation": lab,
    }


def review(db: Session, context: dict) -> tuple[str, dict]:
    """Returns (decision, record). decision is APPROVE / REJECT / WAIT / ERROR."""
    prompt = "Review this trade. Data (JSON):\n" + json.dumps(context, default=str)
    try:
        resp = llm.call(db, SYSTEM, [{"role": "user", "parts": [{"text": prompt}]}], json_output=True)
    except llm.LLMError as e:
        return "ERROR", {"error": str(e)}
    try:
        v = _parse(resp.text)
    except (ValueError, ValidationError, json.JSONDecodeError) as e:
        return "ERROR", {"error": f"AI answer was not valid: {str(e)[:200]}", "raw": resp.text[:1000]}
    return v.decision, v.model_dump() | {"model": llm.get_client().model}
