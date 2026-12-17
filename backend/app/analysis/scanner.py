"""Opportunity scanner: finds *candidate* setups and lists the evidence for and against.

These are NOT trade signals. No strategy has been backtested yet (that is Phase 3), so every candidate
is labelled untested. Each candidate has an invalidation level: where the idea would be wrong.
"""
from app.market_data.instruments import pip_size


def _near(price: float, level: float | None, dist: float) -> bool:
    return level is not None and abs(price - level) <= dist


def trend_pullback(inst: str, tfs: dict) -> dict | None:
    d, h4, h1 = tfs["D"], tfs["H4"], tfs["H1"]
    if d["bias"] != h4["bias"] or d["bias"] == "neutral":
        return None
    side = d["bias"]
    price, atr1 = h1["close"], h1["atr"]
    e = h1["ema"]
    lvl = h1["support"]["high"] if side == "bullish" and h1["support"] else \
          h1["resistance"]["low"] if side == "bearish" and h1["resistance"] else None
    touched = [n for n, v in (("EMA20", e["ema20"]), ("EMA50", e["ema50"]), ("S/R zone", lvl)) if _near(price, v, 0.5 * atr1)]
    rsi_ok = 38 <= h1["rsi"] <= 60 if side == "bullish" else 40 <= h1["rsi"] <= 62
    if not touched or not rsi_ok:
        return None
    swing = h1["structure"]["last_swing_low"] if side == "bullish" else h1["structure"]["last_swing_high"]
    if swing is None:
        return None
    inval = swing - 0.5 * atr1 if side == "bullish" else swing + 0.5 * atr1
    if (side == "bullish" and inval >= price) or (side == "bearish" and inval <= price):
        return None
    return {
        "setup": "Trend pullback", "direction": "buy" if side == "bullish" else "sell", "timeframe": "H1",
        "evidence": [f"Daily and 4-hour bias are both {side}.",
                     f"1-hour price has pulled back to {', '.join(touched)}.",
                     f"1-hour RSI {h1['rsi']} is not stretched."],
        "against": _against(tfs, side),
        "invalidation": round(inval, 6),
        "invalidation_note": f"Idea is wrong if price trades {'below' if side == 'bullish' else 'above'} the last 1-hour swing {'low' if side == 'bullish' else 'high'} plus a half-ATR buffer.",
        "risk_pips": round(abs(price - inval) / pip_size(inst), 1),
    }


def breakout(inst: str, tfs: dict) -> dict | None:
    h4, h1 = tfs["H4"], tfs["H1"]
    bos = h1["break_of_structure"]
    if bos is None or h4["bias"] != bos or h1["volatility"]["state"] == "low" or not h1["adx_rising"]:
        return None
    side, price, atr1 = bos, h1["close"], h1["atr"]
    swing = h1["structure"]["last_swing_low"] if side == "bullish" else h1["structure"]["last_swing_high"]
    if swing is None:
        return None
    inval = swing - 0.25 * atr1 if side == "bullish" else swing + 0.25 * atr1
    if (side == "bullish" and inval >= price) or (side == "bearish" and inval <= price):
        return None
    return {
        "setup": "Breakout", "direction": "buy" if side == "bullish" else "sell", "timeframe": "H1",
        "evidence": [f"1-hour close broke the last swing {'high' if side == 'bullish' else 'low'} ({side} break of structure).",
                     f"4-hour bias agrees ({h4['bias']}).",
                     f"ADX is rising ({h1['regime']['adx']}) and volatility is {h1['volatility']['state']}."],
        "against": _against(tfs, side),
        "invalidation": round(inval, 6),
        "invalidation_note": "Idea is wrong if price falls back through the swing that started the move.",
        "risk_pips": round(abs(price - inval) / pip_size(inst), 1),
    }


def range_reversion(inst: str, tfs: dict) -> dict | None:
    h4, h1 = tfs["H4"], tfs["H1"]
    if h4["regime"]["regime"] != "ranging":
        return None
    price, atr4 = h1["close"], h4["atr"]
    sup, res = h4["support"], h4["resistance"]
    if sup and _near(price, sup["high"], 0.3 * atr4) and h1["rsi"] <= 35:
        side, zone, inval = "bullish", sup, sup["low"] - 0.5 * atr4
    elif res and _near(price, res["low"], 0.3 * atr4) and h1["rsi"] >= 65:
        side, zone, inval = "bearish", res, res["high"] + 0.5 * atr4
    else:
        return None
    return {
        "setup": "Range reversion", "direction": "buy" if side == "bullish" else "sell", "timeframe": "H1",
        "evidence": [f"4-hour market is ranging (ADX {h4['regime']['adx']}).",
                     f"Price is at 4-hour {'support' if side == 'bullish' else 'resistance'} ({zone['touches']} touches).",
                     f"1-hour RSI {h1['rsi']} is stretched."],
        "against": _against(tfs, side),
        "invalidation": round(inval, 6),
        "invalidation_note": "Idea is wrong if price closes beyond the zone plus a half-ATR buffer (the range has broken).",
        "risk_pips": round(abs(price - inval) / pip_size(inst), 1),
    }


def _against(tfs: dict, side: str) -> list[str]:
    out = []
    opp = "bearish" if side == "bullish" else "bullish"
    for t in ("D", "H4", "H1"):
        if tfs[t]["bias"] == opp:
            out.append(f"{t} bias is {opp}.")
    h1 = tfs["H1"]
    if side == "bullish" and h1["resistance"] and h1["close"] and abs(h1["resistance"]["low"] - h1["close"]) < h1["atr"]:
        out.append("Resistance is less than 1 ATR above.")
    if side == "bearish" and h1["support"] and abs(h1["close"] - h1["support"]["high"]) < h1["atr"]:
        out.append("Support is less than 1 ATR below.")
    if h1["volatility"]["state"] == "low":
        out.append("Volatility is low.")
    return out


RULES = (trend_pullback, breakout, range_reversion)


def scan(instrument: str, analysis: dict) -> list[dict]:
    tfs = analysis["timeframes"]
    if not all(tfs[t].get("ok") for t in ("D", "H4", "H1")):
        return []
    out = []
    for rule in RULES:
        c = rule(instrument, tfs)
        if c:
            c["status"] = "untested"
            out.append(c)
    return out
