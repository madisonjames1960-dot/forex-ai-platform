"""Trade plan: one clear, structured plan for every trade the system wants, with honest confidence and a verdict.

Everything comes from numbers the platform already has; nothing is guessed and no AI is involved:
- entry zone, stop, target, size and risk come from the signal and the risk engine,
- market type and evidence for/against come from the plain-language explanation (built from price data),
- confidence comes ONLY from the strategy's results on prices it never saw while being tuned (the Lab's
  out-of-sample part), with a cautious range around them. Few trades -> wide range -> low confidence.

Verdict:
- TRADE: the cautious (90%) estimate of the average result per trade is above zero: the edge is
  statistically supported on unseen data.
- PRACTICE ONLY: the Lab passed it, but with this few unseen trades the cautious estimate is not above zero yet.
  Fine for paper, demo and signals (that is how a demo record is built); real money is blocked.
- NO TRADE: insufficient statistical edge (no unseen-data results) or unsuitable conditions.
A plan can only make trading stricter: it never loosens a risk check.
"""
from __future__ import annotations

import math

from app.market_data.instruments import CATALOGUE, lots, pip_size

Z90 = 1.645
MIN_TRADES_FOR_CONFIDENCE = 20
MAX_DRIFT = 0.25  # same rule as "Ask me first": no entry once price has run a quarter of the stop distance
NO_TRADE_TEXT = "NO TRADE: insufficient statistical edge or unsuitable conditions."


def wilson(wins: float, n: int, z: float = Z90) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def confidence(tested: dict | None) -> dict | None:
    """Calibrated confidence from out-of-sample Lab results: win chance with a 90% range, and the average result per
    trade (R) with a cautious lower estimate. The R spread is estimated from the average win and average loss."""
    if not tested or not tested.get("trades") or tested.get("win_rate") is None:
        return None
    n = int(tested["trades"])
    p = float(tested["win_rate"]) / 100
    lo, hi = wilson(p * n, n)
    exp = tested.get("expectancy_r")
    aw, al = tested.get("avg_win_r"), tested.get("avg_loss_r")
    exp_low = exp_high = None
    if exp is not None:
        exp = float(exp)
        if aw is not None and al is not None:
            var = p * (float(aw) - exp) ** 2 + (1 - p) * (float(al) - exp) ** 2
        else:
            var = 1.0 + exp * exp  # unknown spread: assume about 1R either side (conservative for typical 1-2R targets)
        se = math.sqrt(var / n) if n > 1 else float("inf")
        exp_low, exp_high = round(exp - Z90 * se, 3), round(exp + Z90 * se, 3)
    if n < MIN_TRADES_FOR_CONFIDENCE or exp_low is None:
        level = "low"
    elif exp_low > 0.1 and n >= 60:
        level = "high"
    elif exp_low > 0:
        level = "medium"
    else:
        level = "low"
    text = (f"On {n} trades it never saw while being tuned, it won {p * 100:.0f}% (likely between {lo * 100:.0f}% and "
            f"{hi * 100:.0f}%).")
    if exp is not None:
        text += (f" Average result {exp:+.2f}R per trade; cautious estimate {exp_low:+.2f}R."
                 if exp_low is not None else f" Average result {exp:+.2f}R per trade.")
    return {"level": level, "trades": n, "win_chance": round(p, 3), "win_low": round(lo, 3), "win_high": round(hi, 3),
            "expectancy_r": exp, "expectancy_low": exp_low, "expectancy_high": exp_high, "text": text,
            "source": "Strategy Lab, out-of-sample (unseen prices) only"}


def verdict(conf: dict | None, real_money: bool) -> tuple[str, str]:
    if conf is None:
        return "NO TRADE", NO_TRADE_TEXT + " This strategy has no results on unseen prices for this pair."
    if conf["expectancy_low"] is not None and conf["expectancy_low"] > 0 and conf["trades"] >= MIN_TRADES_FOR_CONFIDENCE:
        return "TRADE", "The edge holds on unseen prices even with a cautious estimate."
    why = (f"With {conf['trades']} unseen trades the cautious estimate ({conf['expectancy_low']:+.2f}R) is not above zero yet, "
           "so the edge is not statistically proven.") if conf["expectancy_low"] is not None else \
        "There are too few unseen trades to measure the edge."
    if real_money:
        return "NO TRADE", NO_TRADE_TEXT + " " + why + " Real money needs a proven edge."
    return "PRACTICE ONLY", why + " Practice (paper, demo or signals) builds the record it needs."


def _dp(instrument: str) -> int:
    ins = CATALOGUE.get(instrument)
    return ins.digits if ins else 5


def build(*, instrument: str, direction: int, entry: float | None, stop: float, target: float | None, units: int,
          risk_usd: float, strategy: str, strategy_name: str | None = None, timeframe: str = "H1",
          reason: str = "", tested: dict | None = None, market: dict | None = None, explain: dict | None = None,
          event_risk: dict | None = None, real_money: bool = False) -> dict:
    """One structured trade plan. `entry` is the live price the risk engine used."""
    dp, pip = _dp(instrument), pip_size(instrument)
    ref = entry if entry is not None else stop
    dist = abs(ref - stop)
    zone_edge = ref + direction * dist * MAX_DRIFT
    rr = round(abs(target - ref) / dist, 2) if target is not None and dist > 0 else None
    conf = confidence(tested)
    v, why = verdict(conf, real_money)
    ex = explain or {}
    ev = event_risk or {}
    blocking = [f"{e.get('currency', '')} {e.get('title', '')}".strip() for e in ev.get("blocking", [])]
    if ev and not ev.get("known", True):
        news = "News calendar unknown right now: treat news risk as unknown."
    elif blocking:
        news = "High-impact news close: " + "; ".join(blocking[:3]) + "."
    else:
        news = ex.get("news_text") or "No high-impact news close for these currencies."
    side = "Buy" if direction == 1 else "Sell"
    return {
        "verdict": v, "verdict_reason": why,
        "pair": instrument.replace("_", "/"), "side": side, "direction": direction, "timeframe": timeframe,
        "strategy": strategy, "strategy_name": strategy_name or strategy,
        "entry": None if entry is None else round(entry, dp),
        "entry_zone": [round(min(ref, zone_edge), dp), round(max(ref, zone_edge), dp)],
        "stop": round(stop, dp), "target": None if target is None else round(target, dp),
        "stop_pips": round(dist / pip, 1), "reward_to_risk": rr,
        "units": int(units), "lots": lots(instrument, int(units)), "risk_usd": round(float(risk_usd), 2),
        "regime": (market or {}).get("primary"), "regime_text": (market or {}).get("headline"),
        "evidence_for": list(ex.get("supports") or [])[:6] or ([reason] if reason else []),
        "evidence_against": list(ex.get("could_fail") or [])[:6],
        "invalidation": (f"The idea is wrong if price reaches the stop at {round(stop, dp)}. Don't enter if price has "
                         f"already moved past {round(zone_edge, dp)} (a quarter of the stop distance)."),
        "event_risk": news,
        "confidence": conf,
        "label": "Possible opportunity, not a guaranteed profit.",
    }


OWNER_CHOICE = "YOUR CHOICE"


def owner_choice(plan: dict) -> dict:
    """The user switched on "Real money before the edge is proven". Only a plan that HAS unseen-data results (the Lab
    passed it, just with too few trades to prove it) changes; with no results at all it stays NO TRADE."""
    conf = plan.get("confidence")
    if plan.get("verdict") == "NO TRADE" and conf is not None:
        plan["verdict"] = OWNER_CHOICE
        plan["verdict_reason"] = ("Real money by your choice: the Lab passed this strategy, but its edge is not "
                                  f"statistically proven yet ({conf['trades']} unseen trades, cautious estimate "
                                  f"{conf['expectancy_low']:+.2f}R). You switched on real money before proof.")
    return plan


def blocks_real_money(plan: dict | None) -> bool:
    return bool(plan) and plan.get("verdict") == "NO TRADE"


def no_trade_summary(report: list[dict]) -> str:
    """The explicit NO TRADE answer for a search that found nothing, with the reasons per strategy and pair."""
    if not report:
        return NO_TRADE_TEXT + " No strategy is switched on."
    lines = [f"- {r['pair']} ({r['strategy']}): {r['result']}" for r in report[:12]]
    return NO_TRADE_TEXT + "\n" + "\n".join(lines)


def your_choice_practice(plan: dict) -> dict:
    """A strategy the owner switched on by choice (the Lab has not proven it), on paper, demo or signals."""
    plan["verdict"] = OWNER_CHOICE
    conf = plan.get("confidence")
    plan["verdict_reason"] = ("Practice by your choice: the Lab has not proven this strategy"
                              + (f" ({conf['trades']} unseen trades so far)." if conf else " (no Lab results for this pair).")
                              + " Paper, demo and signals only; it builds a real record you can judge it on.")
    return plan
