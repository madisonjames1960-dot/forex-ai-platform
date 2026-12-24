"""Read-only intelligence endpoints: market conditions, currency strength, daily briefing, strategy health,
trade explanations and reviews, risk explainer, economic events explained, glossary and data sources.

Nothing here can place, change or close a trade, or change any setting. These endpoints only read.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.calendar import service as calendar
from app.db.models import Decision, Position, User
from app.db.session import get_db
from app.intel import briefing, health
from app.intel import conditions as cond
from app.intel import market as mkt
from app.intel.explain import explain_event, explain_risk, explain_trade, review_trade
from app.intel.plain import GLOSSARY, SOURCES, lookup, source_of_broker
from app.market_data.base import ProviderError
from app.market_data.instruments import MAJORS, check_instrument
from app.strategies import registry
from app.trading import state as st

router = APIRouter(prefix="/api/intel", tags=["intelligence"])


@router.get("/conditions")
def conditions(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.analysis.service import analyse_for_display
    from app.market_data.watch import enabled
    rows = []
    for inst in enabled(db):
        try:
            rows.append(cond.classify(inst, analyse_for_display(db, inst)))
        except ProviderError as e:
            rows.append({"instrument": inst, "primary": "no_data", "labels": ["no_data"], "label_text": "No data",
                         "headline": f"No price data: {e}", "details": [], "source": "none"})
    ch = mkt.changes(db)
    today = mkt.strength_from_changes(ch["today"]) if ch["ok"] else []
    five = mkt.strength_from_changes(ch["five_days"]) if ch["ok"] else []
    return {"pairs": rows,
            "strength": {"today": today, "five_days": five,
                         "today_text": mkt.strength_sentence(today, "today"),
                         "five_days_text": mkt.strength_sentence(five, "over the last 5 days"),
                         "live": ch.get("live", False), "error": ch.get("error"),
                         "how": ("Each currency's move against the US dollar, minus the average of all eight. "
                                 "Above 0 = stronger than the group, below 0 = weaker.")},
            "meanings": cond.MEANING, "generated_at": datetime.now(timezone.utc).isoformat()}


@router.get("/conditions/{instrument}")
def condition_one(instrument: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.analysis.service import analyse_instrument
    try:
        inst = check_instrument(instrument)
    except ValueError as e:
        raise HTTPException(404, str(e))
    try:
        return cond.classify(inst, analyse_instrument(db, inst))
    except ProviderError as e:
        raise HTTPException(502, f"No price data: {e}")


@router.get("/briefing")
def get_briefing(refresh: bool = False, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return briefing.get(db, refresh=refresh)


@router.get("/health")
def strategy_health(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return health.report(db)


def decision_explanation(db: Session, d: Decision) -> dict:
    """The explanation saved when the decision was made; for older decisions, rebuilt from what was saved."""
    p = d.proposal or {}
    if p.get("explain"):
        return p["explain"]
    acct_info = st.account_state(db, {}, datetime.now(timezone.utc))[1]
    return explain_trade(strategy=d.strategy, strategy_name=registry.name_of(db, d.strategy), instrument=d.instrument,
                         direction=d.direction, price=p.get("entry_ref"), stop=p.get("stop") or 0, target=p.get("target"),
                         units=p.get("units") or 0, risk_usd=p.get("risk_usd") or 0, equity=acct_info.get("equity"),
                         signal_reason=p.get("reason") or d.reason, source=source_of_broker(acct_info.get("broker")),
                         market=p.get("market"), tested=p.get("tested"), events=[], news_known=True) | {
        "rebuilt": True, "rebuilt_note": "Rebuilt later from the saved decision; market details at the time weren't saved."}


@router.get("/decisions/{decision_id}/explain")
def explain_decision(decision_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    d = db.get(Decision, decision_id)
    if d is None:
        raise HTTPException(404, "No such decision.")
    out = decision_explanation(db, d)
    blocked = [c["detail"] for c in (d.checks or []) if not c.get("passed")]
    return {"decision_id": d.id, "outcome": d.outcome, "explain": out,
            "blocked_by": blocked, "ai_review": (d.ai_record or {}).get("reasoning") if d.ai_record else None,
            "outcome_text": {"approved": "The trade was placed.", "rejected": "The safety rules stopped this trade.",
                             "ai_rejected": "The AI reviewer said no to this trade.",
                             "ai_wait": "The AI reviewer said wait, so no trade.",
                             "broker_rejected": "The broker (or the last safety check) refused the order.",
                             "unverified": "The order's result wasn't confirmed yet."}.get(d.outcome, d.outcome)}


@router.get("/positions/{position_id}/review")
def review(position_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.trading.routes import _pos
    p = db.get(Position, position_id)
    if p is None:
        raise HTTPException(404, "No such trade.")
    if p.status != "closed":
        raise HTTPException(409, "This trade is still open. The review is written once it closes.")
    d = db.scalar(select(Decision).where(Decision.position_id == p.id))
    n = db.scalar(select(func.count()).select_from(Position).where(
        Position.status == "closed", Position.strategy == p.strategy, Position.instrument == p.instrument,
        Position.broker == p.broker)) or 0
    return {"position_id": p.id, **review_trade(_pos(p), d.proposal if d else None, n)}


class RiskIn(BaseModel):
    risk_per_trade_pct: float = Field(gt=0, le=10)
    max_daily_loss_pct: float = Field(gt=0, le=50)
    max_weekly_loss_pct: float = Field(gt=0, le=80)
    max_drawdown_pct: float = Field(gt=0, le=90)
    max_open_positions: int = Field(ge=1, le=50)
    max_leverage: float = Field(gt=0, le=100)
    stop_pips: float = Field(20, gt=0, le=500)
    instrument: str = "EUR_USD"


@router.post("/risk/explain")
def risk_explain(body: RiskIn, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Explain settings (saved or not yet saved) in dollars for this account. Changes nothing."""
    try:
        inst = check_instrument(body.instrument)
    except ValueError as e:
        raise HTTPException(422, str(e))
    from app.trading.cycle import _quotes
    quotes = _quotes(db)[0]
    _, info = st.account_state(db, quotes, datetime.now(timezone.utc))
    price = (quotes.get(inst) or {}).get("mid")
    return explain_risk(equity=info["equity"], risk_pct=body.risk_per_trade_pct, daily_pct=body.max_daily_loss_pct,
                        weekly_pct=body.max_weekly_loss_pct, drawdown_pct=body.max_drawdown_pct,
                        max_open=body.max_open_positions, leverage=body.max_leverage, stop_pips=body.stop_pips,
                        instrument=inst, price=price, source=source_of_broker(info.get("broker")))


@router.get("/calendar")
def calendar_explained(days: int = Query(7, ge=1, le=14), db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    known = calendar.configured() and calendar.event_risk(db, ["USD"], now)["known"]
    evs = calendar.upcoming(db, now, days=days)
    return {"events": [{**e, "explained": explain_event(e)} for e in evs], "calendar_known": bool(known),
            "limits": ["The free calendar gives the forecast and the previous number, but not the actual result.",
                       "World events (wars, elections, trade disputes) aren't covered: there is no reliable free source here."]}


@router.get("/glossary")
def glossary(_: User = Depends(get_current_user)):
    return {"terms": [{"term": k, "meaning": v[0], "example": v[1]} for k, v in sorted(GLOSSARY.items())]}


@router.get("/glossary/{term}")
def glossary_term(term: str, _: User = Depends(get_current_user)):
    hit = lookup(term)
    if not hit:
        raise HTTPException(404, "I don't have that word in the glossary yet. Ask the tutor in the chat.")
    return hit


@router.get("/sources")
def sources(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """What data the explanations can and can't use right now."""
    from app.ai import llm
    from app.trading.cycle import _quotes
    now = datetime.now(timezone.utc)
    quotes, err = _quotes(db)
    known = calendar.configured() and calendar.event_risk(db, ["USD"], now)["known"]
    return {"items": [
        {"name": "Live prices", "ok": bool(quotes) and not err, "detail": err or "From the server's OANDA practice account."},
        {"name": "Economic calendar", "ok": bool(known),
         "detail": "Forex Factory weekly list: forecast and previous numbers, no actual results." if known
         else "Not read in the last 26 hours, so upcoming news is unknown."},
        {"name": "AI explanations", "ok": llm.configured(),
         "detail": "Google Gemini (free key, daily cap). Without it you still get the rule-based explanations."},
        {"name": "World news", "ok": False, "detail": "Not covered: there is no reliable free news source connected."},
    ], "labels": SOURCES}
