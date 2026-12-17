from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.ai import assistant, llm, research
from app.auth.deps import get_current_user
from app.core.audit import audit
from app.core.config import get_settings
from app.db.models import ChatMessage, ResearchReport, StrategyDeployment, User
from app.db.session import get_db

router = APIRouter(tags=["ai"])


def _msg(m: ChatMessage) -> dict:
    return {"id": m.id, "role": m.role, "content": m.content, "tools_used": m.tools_used or [], "actions": m.actions or [],
            "source": m.source, "time": m.created_at.isoformat()}


@router.get("/api/ai/status")
def status(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    s = get_settings()
    return {"configured": llm.configured(), "provider": "gemini", "model": s.gemini_model, "usage_today": llm.usage_today(db)}


@router.post("/api/ai/test")
def test(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        r = llm.call(db, "Reply with the single word OK.", [{"role": "user", "parts": [{"text": "Connection test"}]}])
    except llm.LLMError as e:
        audit(db, user.email, "ai.test_failed", reason=str(e))
        raise HTTPException(503 if isinstance(e, llm.LLMNotConfigured) else 502, str(e))
    audit(db, user.email, "ai.test_ok")
    return {"ok": True, "reply": r.text[:100], "model": llm.get_client().model}


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.get("/api/chat")
def messages(limit: int = 60, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(ChatMessage).order_by(ChatMessage.id.desc()).limit(min(max(limit, 1), 200))).all()
    return {"messages": [_msg(m) for m in rows[::-1]], "ai_configured": llm.configured(), "help": assistant.HELP}


@router.post("/api/chat")
def send(body: ChatIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    reply = assistant.chat(db, body.text.strip(), user.email)
    return {"reply": _msg(reply)}


@router.delete("/api/chat")
def clear(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    db.execute(delete(ChatMessage))
    db.commit()
    audit(db, user.email, "chat.cleared")
    return {"cleared": True}


@router.get("/api/research")
def reports(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(ResearchReport).order_by(ResearchReport.id.desc()).limit(10)).all()
    return {"reports": [{"id": r.id, "findings": r.findings, "summary": r.summary, "time": r.created_at.isoformat()} for r in rows]}


@router.post("/api/research")
def new_report(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = research.generate(db, user.email)
    audit(db, user.email, "research.generated", report_id=r.id)
    return {"id": r.id, "findings": r.findings, "summary": r.summary, "time": r.created_at.isoformat()}


class AIReviewIn(BaseModel):
    ai_review: Literal["off", "advisory", "veto"]


@router.post("/api/trading/deployments/{dep_id}/ai-review")
def set_ai_review(dep_id: int, body: AIReviewIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    dep = db.get(StrategyDeployment, dep_id)
    if not dep:
        raise HTTPException(404, "Not found")
    before = dep.ai_review
    dep.ai_review = body.ai_review
    db.commit()
    audit(db, user.email, "trading.ai_review", deployment_id=dep_id, before=before, after=body.ai_review)
    return {"id": dep.id, "ai_review": dep.ai_review}
