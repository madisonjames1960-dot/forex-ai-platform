"""Trade memory: what the market looked like when a trade opened, what was expected and what actually happened.

Saved on the position when it opens (never changes afterwards), and an exit check worked out when it closes:
- market type, session, news state, spread, the plan's verdict and confidence,
- expected entry (the price the risk engine used) vs the actual fill: slippage in pips (positive = worse for us),
- at the exit: the planned level (stop or target) vs the actual exit price.
"""
from datetime import datetime

from app.market_data.instruments import pip_size
from app.market_data.sessions import session_status


def at_open(pos, proposal: dict | None, quote: dict | None, now: datetime, how: str) -> dict:
    p = proposal or {}
    plan = p.get("plan") or {}
    pip = pip_size(pos.instrument)
    expected = p.get("entry_ref")
    fill = round(float(pos.entry_price), 8)
    slip = None if expected is None else round((fill - float(expected)) * pos.direction / pip, 1)
    spread = None
    if quote and quote.get("ask") is not None and quote.get("bid") is not None:
        spread = round((float(quote["ask"]) - float(quote["bid"])) / pip, 1)
    sess = [x["name"] for x in session_status(now).get("sessions", []) if x.get("active")]
    conf = plan.get("confidence") or {}
    return {
        "how": how,  # cycle (automatic) | approved (you tapped Approve)
        "regime": plan.get("regime") or (p.get("market") or {}).get("primary"),
        "regime_text": plan.get("regime_text") or (p.get("market") or {}).get("headline"),
        "sessions": sess, "event_risk": plan.get("event_risk"),
        "plan_verdict": plan.get("verdict"), "confidence": conf.get("level"),
        "expected_entry": None if expected is None else float(expected), "fill": fill,
        "slippage_pips": slip, "spread_pips": spread, "atr": p.get("atr"),
        "planned_stop": float(pos.stop), "planned_target": None if pos.target is None else float(pos.target),
        "saved_at": now.isoformat(),
    }


def exit_quality(pos) -> dict | None:
    """Planned exit level vs the actual exit price, for trades that closed at their stop or target."""
    if pos.status != "closed" or pos.exit_price is None:
        return None
    mem = pos.memory or {}
    reason = (pos.exit_reason or "").lower()
    pip = pip_size(pos.instrument)
    planned = None
    if "stop" in reason:
        planned = float(pos.stop)
    elif "target" in reason and pos.target is not None:
        planned = float(pos.target)
    out = {"reason": pos.exit_reason, "exit": float(pos.exit_price)}
    if planned is not None:
        # positive = worse than planned (a buy exits lower, a sell exits higher)
        out["planned"] = planned
        out["slippage_pips"] = round((planned - float(pos.exit_price)) * pos.direction / pip, 1)
    if mem.get("slippage_pips") is not None:
        out["entry_slippage_pips"] = mem["slippage_pips"]
    return out
