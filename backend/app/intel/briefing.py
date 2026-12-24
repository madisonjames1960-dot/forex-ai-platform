"""Daily market briefing.

1. Facts are gathered by code: currency strength, biggest movers, each pair's condition, upcoming important news,
   and reasons to be careful. Each fact says where it came from.
2. The plain briefing is written from those facts by fixed rules, so there's always one, even without AI.
3. If Gemini is connected, it rewrites the same facts in a mentor's voice, split into confirmed facts, possible
   explanations and its own view. It gets only the facts and is told not to add any; if its answer is not valid
   JSON in the expected shape, the rule-based text is used.
One briefing per user per trading day (the day starts 17:00 New York). "Refresh" builds a new one at most hourly.
"""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.calendar import service as calendar
from app.db.models import Briefing
from app.intel import conditions as cond
from app.intel import market as mkt
from app.intel.explain import day_key, minutes_text
from app.intel.plain import SOURCES, ccy, pair
from app.intel.style import MENTOR_STYLE
from app.market_data.base import ProviderError
from app.market_data.instruments import MAJORS

REFRESH_MINUTES = 60


def gather(db: Session, now: datetime) -> dict:
    from app.analysis.service import analyse_for_display
    ch = mkt.changes(db)
    strength = mkt.strength_from_changes(ch["today"]) if ch["ok"] else []
    strength5 = mkt.strength_from_changes(ch["five_days"]) if ch["ok"] else []
    pairs = []
    from app.market_data.watch import enabled
    for inst in enabled(db):
        try:
            pairs.append(cond.classify(inst, analyse_for_display(db, inst)))
        except ProviderError:
            pairs.append({"instrument": inst, "primary": "no_data", "labels": ["no_data"],
                          "headline": f"No price data for {pair(inst)} right now.", "details": []})
    ev_known = calendar.configured() and calendar.event_risk(db, ["USD"], now)["known"]
    events = [e for e in calendar.upcoming(db, now, days=2) if e["impact"] == "high" and not e["all_day"]
              and -60 <= e["minutes_away"] <= 24 * 60]
    from app.market_data.sessions import session_status
    sess = session_status(now)
    cautions = []
    if not sess["market_open"]:
        cautions.append("The forex market is closed (weekend). Prices won't move until it reopens.")
    jumpy = [p["instrument"] for p in pairs if "high_volatility" in p.get("labels", [])]
    odd = [p["instrument"] for p in pairs if "unusual_move" in p.get("labels", [])]
    if jumpy:
        cautions.append(f"Unusually jumpy right now: {', '.join(pair(i) for i in jumpy)}. Stops get hit more easily.")
    if odd:
        cautions.append(f"Unusually big moves just happened on {', '.join(pair(i) for i in odd)}. The cause isn't confirmed.")
    soon = [e for e in events if 0 <= e["minutes_away"] <= 6 * 60]
    if soon:
        cautions.append("Important news in the next few hours: " + "; ".join(
            f"{e['currency']} {e['title']} {minutes_text(e['minutes_away'])}" for e in soon[:4]) + ". Prices can jump around it.")
    if not ev_known:
        cautions.append("The economic calendar couldn't be read recently, so I can't see upcoming news.")
    if not ch["ok"]:
        cautions.append(f"Live prices aren't available: {ch.get('error')}")
    return {"time": now.isoformat(), "market_open": sess["market_open"],
            "prices_live": bool(ch.get("ok") and ch.get("live")),
            "strength_today": strength, "strength_5d": strength5,
            "movers_today": mkt.movers(ch.get("today") or {}),
            "pairs": [{k: p.get(k) for k in ("instrument", "primary", "labels", "headline")} for p in pairs],
            "events_24h": [{k: e[k] for k in ("title", "currency", "time", "minutes_away", "forecast", "previous")}
                           for e in events],
            "calendar_known": bool(ev_known), "cautions": cautions,
            "sources": {"prices": SOURCES["live"], "conditions": "1-hour, 4-hour and daily candles",
                        "calendar": "Forex Factory weekly calendar (forecast and previous numbers; no actual results)"}}


def rule_text(f: dict) -> dict:
    """The plain briefing, written by fixed rules from the facts only."""
    st = f["strength_today"]
    if st:
        top, bottom = st[0], st[-1]
        if top["score"] - bottom["score"] < 0.15:
            headline = "A quiet market so far today: no currency is clearly stronger than the others."
        else:
            headline = f"The {top['name']} is the strongest currency today, and the {bottom['name']} is the weakest."
    else:
        headline = "I can't read live prices right now, so there's no market picture today."
    confirmed = []
    if f["movers_today"]:
        confirmed.append("Biggest moves since the trading day began: " + ", ".join(
            f"{pair(m['instrument'])} {m['change_pct']:+.2f}%" for m in f["movers_today"]) + ".")
    trending = [p for p in f["pairs"] if p["primary"] in ("trending_up", "trending_down")]
    sideways = [p for p in f["pairs"] if p["primary"] == "sideways"]
    if trending:
        confirmed.append("Clear trends on the 1-hour chart: " + ", ".join(
            f"{pair(p['instrument'])} ({'up' if p['primary'] == 'trending_up' else 'down'})" for p in trending) + ".")
    if sideways:
        confirmed.append("Moving sideways (no clear direction): " + ", ".join(pair(p["instrument"]) for p in sideways) + ".")
    if f["events_24h"]:
        confirmed.append("Important news in the next 24 hours: " + "; ".join(
            f"{e['currency']} {e['title']} {minutes_text(e['minutes_away'])}" for e in f["events_24h"][:5]) + ".")
    elif f["calendar_known"]:
        confirmed.append("No high-impact news in the next 24 hours for the currencies we trade.")
    possible = []
    if st and f["events_24h"]:
        movers_ccy = {st[0]["currency"], st[-1]["currency"]}
        linked = [e for e in f["events_24h"] if e["currency"] in movers_ccy and e["minutes_away"] < 0]
        if linked:
            possible.append(f"{linked[0]['currency']} news ({linked[0]['title']}) came out recently and may be part of the "
                            "move, but I can't confirm that from the data.")
    if f["cautions"] or f["events_24h"]:
        view = "My view: be patient today. Watching is a perfectly good choice when news is close or the market is jumpy."
    elif not f["market_open"]:
        view = "My view: nothing to do until the market reopens."
    else:
        view = "My view: nothing unusual stands out. Let the system follow its rules, and keep an eye on its trades."
    return {"headline": headline, "confirmed": confirmed, "possible": possible, "view": view,
            "cautions": f["cautions"],
            "note": "Market views are never certain. No one can reliably predict prices."}


AI_SYSTEM = MENTOR_STYLE + """

TASK: Write today's short market briefing for the user from the FACTS JSON you are given.
- Use ONLY the facts given. Do not add any price, number, news, event or cause that is not in the facts.
- "confirmed": things the facts state directly (max 4 short sentences).
- "possible": possible explanations, only where the facts support a link (e.g. a news event for a currency that
  moved). Say clearly they are possible, not confirmed. Empty list if none.
- "view": one or two sentences starting with "My view:". A suggestion like watching or being careful, never a
  prediction or a trade call.
- "headline": one plain sentence, the most important thing today.
Return JSON only: {"headline": str, "confirmed": [str], "possible": [str], "view": str}"""


def ai_text(db: Session, facts: dict) -> dict | None:
    from app.ai import llm
    if not llm.configured():
        return None
    slim = {k: facts[k] for k in ("market_open", "prices_live", "movers_today", "pairs", "events_24h", "cautions",
                                  "calendar_known")}
    slim["strength_today"] = [{"currency": r["name"], "score_pct": r["score"]} for r in facts["strength_today"]]
    try:
        resp = llm.call(db, AI_SYSTEM, [{"role": "user", "parts": [{"text": "FACTS:\n" + json.dumps(slim, default=str)}]}],
                        json_output=True)
        out = json.loads(resp.text)
    except (llm.LLMError, ValueError, TypeError):
        return None
    if not isinstance(out, dict) or not isinstance(out.get("headline"), str) or not isinstance(out.get("view"), str):
        return None
    conf = [str(x) for x in out.get("confirmed") or [] if isinstance(x, str)][:5]
    poss = [str(x) for x in out.get("possible") or [] if isinstance(x, str)][:3]
    view = out["view"] if out["view"].startswith("My view") else "My view: " + out["view"]
    return {"headline": out["headline"][:300], "confirmed": conf, "possible": poss, "view": view[:400]}


def get(db: Session, now: datetime | None = None, refresh: bool = False) -> dict:
    now = now or datetime.now(timezone.utc)
    day = day_key(now)
    row = db.scalar(select(Briefing).where(Briefing.day == day).order_by(Briefing.id.desc()).limit(1))
    fresh_enough = row is not None and (now - row.created_at) < timedelta(minutes=REFRESH_MINUTES)
    # A briefing written while prices were down is rebuilt by itself after 10 minutes.
    stale_no_prices = row is not None and not (row.facts or {}).get("prices_live") and \
        (now - row.created_at) >= timedelta(minutes=10)
    if row is not None and not stale_no_prices and (not refresh or fresh_enough):
        return _out(row)
    facts = gather(db, now)
    content = rule_text(facts)
    written_by = "rules"
    ai = ai_text(db, facts)
    if ai:
        content = {**content, **ai, "rules_version": rule_text(facts)}
        written_by = "ai"
    row = Briefing(day=day, facts=facts, content=content, written_by=written_by, created_at=now)
    db.add(row)
    db.commit()
    return _out(row)


def _out(row: Briefing) -> dict:
    return {"day": row.day, "created_at": row.created_at.isoformat(), "written_by": row.written_by,
            "written_by_text": ("Written by the AI from the facts below (it was told not to add anything)."
                                if row.written_by == "ai" else "Written by fixed rules from the facts below (no AI)."),
            **row.content, "facts": row.facts,
            "can_refresh_after": (row.created_at + timedelta(minutes=REFRESH_MINUTES)).isoformat()}


__all__ = ["get", "gather", "rule_text", "ccy"]
