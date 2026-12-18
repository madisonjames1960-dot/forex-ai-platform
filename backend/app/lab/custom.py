"""Learn a trading method from a YouTube video.

Gemini watches a public YouTube video and fills in a fixed rule form (app.strategies.rules.Recipe). It
never writes code. The owner reads and edits the rules, and nothing runs until the owner approves.
An approved method is only a Lab candidate: it is tested on real history like the built-in strategies,
and can be switched on (practice only, same risk limits) only after a 'promising' Lab result.
"""
import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.auth.deps import get_current_user
from app.core.audit import audit
from app.db.models import CustomStrategy, StrategyDeployment, User
from app.db.session import get_db
from app.strategies.registry import PREFIX
from app.strategies.rules import DEFAULT_PERIOD, Recipe

router = APIRouter(prefix="/api/lab/custom", tags=["lab"])

# The website forwards /api/... to this server, and Vercel ends a forwarded request after 120 seconds.
# So the whole learning step (video read + one optional repair) must finish in about 110 seconds.
TOTAL_BUDGET = 108.0
VIDEO_TIMEOUT = 95.0
MIN_FIX_SECONDS = 12.0
MAX_ACTIVE = 30  # drafts + approved, to keep the Lab list readable
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}


def youtube_url(raw: str) -> str:
    """Return https://www.youtube.com/watch?v=<id> or raise ValueError with a plain message."""
    raw = raw.strip()
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    u = urlparse(raw)
    host = (u.hostname or "").lower()
    vid = None
    if host not in YT_HOSTS:
        raise ValueError("Only YouTube links work. TikTok, Instagram and other sites can't be read by the AI.")
    if host.endswith("youtu.be"):
        vid = u.path.strip("/").split("/")[0]
    elif u.path == "/watch":
        vid = (parse_qs(u.query).get("v") or [""])[0]
    else:
        parts = u.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed"):
            vid = parts[1]
    if not vid or not _ID.match(vid):
        raise ValueError("That doesn't look like a YouTube video link. Copy the link from the video's Share button.")
    return f"https://www.youtube.com/watch?v={vid}"


INDICATORS = ", ".join(f"{k} (period, default {DEFAULT_PERIOD[k]})" if k in DEFAULT_PERIOD else k for k in [
    "close", "open", "high", "low", "ema", "sma", "rsi", "atr", "adx", "plus_di", "minus_di", "macd", "macd_signal",
    "macd_hist", "bb_upper", "bb_middle", "bb_lower", "highest_high", "lowest_low", "swing_high", "swing_low"])

SYSTEM = f"""You study a forex trading video and turn the trader's method into exact, testable rules.

You may ONLY use this rule form. Never invent other indicators or fields.
The app trades 1-hour candles (H1) on EUR/USD, GBP/USD, USD/JPY and similar majors. Every rule is checked
when a 1-hour candle closes. If the trader uses another timeframe, translate the idea to 1-hour candles and say so
in "assumptions".

Indicators an operand can use: {INDICATORS}.
- highest_high / lowest_low: the highest high / lowest low of the N candles BEFORE the current one (for breakouts).
- swing_high / swing_low: the last confirmed swing point; period = candles on each side (2 to 10).
- macd uses 12/26/9. bb_* use 2 standard deviations.
- "shift": how many candles back (0 = the current closed candle, 1 = the previous one). Never negative.
- An operand is either {{"ind": ..., "period": ..., "shift": ...}} or {{"value": <number>}}.
A condition is {{"left": operand, "op": one of > < >= <= crosses_above crosses_below, "right": operand}}.
All conditions on one side must be true at the same time. At most 8 per side.

Stop loss ("stop"), choose one:
- {{"kind": "atr", "mult": 0.5-6}}  (mult x ATR(14) from the entry)
- {{"kind": "swing", "width": 2-10, "buffer_atr": 0-2}}  (beyond the last swing low for buys / swing high for sells)
- {{"kind": "pips", "pips": 3-300}}
Profit target ("target"): {{"rr": 0.5-10}} = a multiple of the risk. A target is required; if the trader trails or
exits by feel, pick the closest fixed multiple and say so in "assumptions".
"max_bars": optional time exit in 1-hour candles. "sessions": optional list from asia, london, new_york (UTC hours
0-7, 7-16, 12-21); leave empty for any time.

Answer with ONE JSON object, no other text:
{{
  "video_title": "the video's title",
  "name": "short name for the method, max 60 characters",
  "summary": "2-3 plain sentences: what the trader does and why",
  "can_copy": "yes" | "partly" | "no",
  "why_not": ["parts of the method the rule form can't express, e.g. chart patterns read by eye, news, feel,
               order flow, results only shown on old charts after the fact"],
  "unclear": ["things the video doesn't say clearly, that the owner should check"],
  "assumptions": ["choices you made to fill gaps"],
  "pairs": ["pairs the trader uses, like EUR_USD"],
  "rules": {{"long": [...], "short": [...], "stop": {{...}}, "target": {{"rr": ...}}, "max_bars": null,
            "sessions": []}} or null when can_copy is "no"
}}
Be honest. Copy what the trader actually says; do not improve the method. If the video is not about a trading
method, set can_copy to "no" and explain in why_not. Write all text in simple English."""

EXAMPLE = {"long": [{"left": {"ind": "ema", "period": 9}, "op": "crosses_above", "right": {"ind": "ema", "period": 21}}],
           "short": [], "stop": {"kind": "atr", "mult": 1.5}, "target": {"rr": 2}, "max_bars": None, "sessions": ["london"]}


class Draft(BaseModel):
    video_title: str | None = None
    name: str = "Video method"
    summary: str = ""
    can_copy: str = "partly"
    why_not: list[str] = Field(default_factory=list)
    unclear: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    pairs: list[str] = Field(default_factory=list)
    rules: Recipe | None = None

    @field_validator("can_copy")
    @classmethod
    def _cc(cls, v):
        return v if v in ("yes", "partly", "no") else "partly"

    @field_validator("why_not", "unclear", "assumptions", "pairs", mode="before")
    @classmethod
    def _lst(cls, v):
        return [str(x)[:400] for x in (v or [])][:12]


def _parse(text: str) -> Draft:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("The answer was not JSON.")
    return Draft.model_validate(json.loads(t[start:end + 1]))


def learn(db: Session, url: str, start_min: float | None, end_min: float | None) -> tuple[Draft, str]:
    """Ask Gemini to watch the video. One repair call (text only, no video) if the rules don't fit the form."""
    part: dict = {"file_data": {"file_uri": url}}
    if start_min is not None or end_min is not None:
        meta = {}
        if start_min is not None:
            meta["start_offset"] = f"{int(start_min * 60)}s"
        if end_min is not None:
            meta["end_offset"] = f"{int(end_min * 60)}s"
        part["video_metadata"] = meta
    contents = [{"role": "user", "parts": [part, {"text": "Turn this trader's method into rules, as instructed."}]}]
    started = time.monotonic()
    try:
        resp = llm.call(db, SYSTEM, contents, json_output=True, timeout=VIDEO_TIMEOUT, low_media=True)
    except llm.LLMError as e:
        if "too long" in str(e):
            raise llm.LLMError("The AI took too long to watch this video. Tick \"Only use part of the video\" and pick "
                               "the minutes that explain the method (10 to 20 minutes works best).") from e
        raise
    try:
        return _parse(resp.text), resp.text
    except (ValueError, ValidationError) as e:
        err = str(e)[:1500]
    left = TOTAL_BUDGET - (time.monotonic() - started)
    if left < MIN_FIX_SECONDS:
        raise llm.LLMError("The AI's rules didn't fit the app's rule form. Try again, or pick the part of the video "
                           "that explains the method.")
    fix = [{"role": "user", "parts": [{"text": (
        "This JSON answer does not fit the rule form.\n\nAnswer:\n" + resp.text[:12000] +
        "\n\nProblems:\n" + err + "\n\nExample of valid rules: " + json.dumps(EXAMPLE) +
        "\n\nReturn the corrected JSON object only. If a rule can't be expressed, drop it and add it to why_not.")}]}]
    resp2 = llm.call(db, SYSTEM, fix, json_output=True, timeout=left)
    try:
        return _parse(resp2.text), resp2.text
    except (ValueError, ValidationError) as e2:
        raise llm.LLMError("The AI's rules didn't fit the app's rule form, even after one retry. "
                           "Try again, or pick the part of the video that explains the method.") from e2


def _key(row: CustomStrategy) -> str:
    return f"{PREFIX}{row.id}"


def _out(row: CustomStrategy) -> dict:
    try:
        recipe = Recipe.model_validate(row.rules) if row.rules else None
        plain, problem = (recipe.plain() if recipe else None), None
    except ValidationError as e:
        plain, problem = None, "; ".join(x["msg"] for x in e.errors())[:400]
    return {"id": row.id, "key": _key(row), "name": row.name, "source_url": row.source_url,
            "video_title": row.video_title, "summary": row.summary, "rules": row.rules or None, "plain": plain,
            "problem": problem, "notes": row.notes or {}, "status": row.status, "version": row.version,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None}


def _switch_off(db: Session, row: CustomStrategy) -> int:
    deps = db.scalars(select(StrategyDeployment).where(StrategyDeployment.strategy == _key(row),
                                                       StrategyDeployment.enabled.is_(True))).all()
    for d in deps:
        d.enabled = False
    return len(deps)


def _get(db: Session, cid: int) -> CustomStrategy:
    row = db.get(CustomStrategy, cid)
    if row is None or row.status == "discarded":
        raise HTTPException(404, "Method not found.")
    return row


class FromVideoIn(BaseModel):
    url: str = Field(max_length=300)
    start_min: float | None = Field(None, ge=0, le=600)
    end_min: float | None = Field(None, gt=0, le=600)

    @field_validator("url")
    @classmethod
    def _u(cls, v):
        return youtube_url(v)


@router.get("")
def list_methods(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(CustomStrategy).where(CustomStrategy.status != "discarded")
                      .order_by(CustomStrategy.id.desc())).all()
    return {"items": [_out(r) for r in rows], "ai_connected": llm.configured()}


@router.post("/from-video", status_code=201)
def from_video(body: FromVideoIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if body.start_min is not None and body.end_min is not None and body.end_min <= body.start_min:
        raise HTTPException(422, "The end minute must be after the start minute.")
    active = db.scalars(select(CustomStrategy.id).where(CustomStrategy.status != "discarded")).all()
    if len(active) >= MAX_ACTIVE:
        raise HTTPException(409, f"You already have {MAX_ACTIVE} methods. Discard some first.")
    try:
        draft, _raw = learn(db, body.url, body.start_min, body.end_min)
    except llm.LLMError as e:
        raise HTTPException(503 if isinstance(e, llm.LLMNotConfigured) else 502, str(e))
    notes = {"can_copy": draft.can_copy, "why_not": draft.why_not, "unclear": draft.unclear,
             "assumptions": draft.assumptions, "pairs": draft.pairs,
             "clip": {"start_min": body.start_min, "end_min": body.end_min}}
    row = CustomStrategy(name=(draft.name or "Video method")[:80], source_url=body.url,
                         video_title=(draft.video_title or "")[:300] or None, summary=draft.summary[:2000],
                         rules=draft.rules.model_dump(mode="json") if draft.rules else {}, notes=notes,
                         status="draft", version=1, created_by=user.email)
    db.add(row)
    db.commit()
    audit(db, user.email, "lab.custom_learned", id=row.id, url=body.url, can_copy=draft.can_copy)
    return _out(row)


class EditIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    rules: dict | None = None


@router.put("/{cid}")
def edit(cid: int, body: EditIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, cid)
    changed_rules = False
    if body.rules is not None:
        try:
            recipe = Recipe.model_validate(body.rules)
        except ValidationError as e:
            raise HTTPException(422, "; ".join(f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}"
                                               for x in e.errors())[:600])
        new = recipe.model_dump(mode="json")
        changed_rules = new != row.rules
        row.rules = new
    if body.name is not None:
        row.name = body.name.strip()
    switched_off = 0
    if changed_rules:
        row.version += 1  # old Lab results no longer count for this method
        if row.status == "approved":
            row.status = "draft"
            row.approved_by = None
            switched_off = _switch_off(db, row)
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, user.email, "lab.custom_edited", id=row.id, rules_changed=changed_rules, version=row.version,
          switched_off=switched_off)
    return _out(row)


@router.post("/{cid}/approve")
def approve(cid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, cid)
    try:
        Recipe.model_validate(row.rules)
    except ValidationError:
        raise HTTPException(409, "This method has no complete rules yet, so it can't be tested.")
    row.status = "approved"
    row.approved_by = user.email
    db.commit()
    audit(db, user.email, "lab.custom_approved", id=row.id, version=row.version)
    return _out(row)


@router.post("/{cid}/discard")
def discard(cid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _get(db, cid)
    row.status = "discarded"
    n = _switch_off(db, row)
    db.commit()
    audit(db, user.email, "lab.custom_discarded", id=row.id, switched_off=n)
    return {"discarded": True, "switched_off": n}
