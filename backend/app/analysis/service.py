"""Multi-timeframe analysis per pair. Uses only complete candles from the market data service."""
import threading
import time

import numpy as np
from sqlalchemy.orm import Session

from app.analysis.indicators import adx, atr, bars_to_frame, bollinger, ema, macd, rsi
from app.analysis.structure import (break_of_structure, find_swings, nearest_levels, regime, sr_zones,
                                    structure_trend, volatility_state)
from app.core.config import get_settings
from app.market_data import service as market
from app.market_data.instruments import pip_size

TIMEFRAMES = ("D", "H4", "H1")  # the core three used by the scanner, conditions and the trading engine
# Extra timeframes, fetched only when asked for (one pair at a time). M1/M5 are never fetched unless named.
LADDER = ("W", "D", "H4", "H1", "M30", "M15", "M5", "M1")
LADDER_DEFAULT = ("W", "D", "H4", "H1", "M30", "M15")
LABELS = {"W": "Weekly", "D": "Daily", "H4": "4-hour", "H1": "1-hour", "M30": "30-min", "M15": "15-min",
          "M5": "5-min", "M1": "1-min"}
# Short timeframes go stale fast, so they are cached for less time (seconds).
CACHE_CAP = {"M1": 30, "M5": 60, "M15": 120, "M30": 300}
BARS = 300
MIN_BARS = 220  # EMA200 + margin

_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_lock = threading.Lock()


def clear_cache():
    with _lock:
        _cache.clear()
    clear_display_cache()


def _f(x, nd=6):
    return None if x is None or not np.isfinite(x) else round(float(x), nd)


def analyse_frame(df, instrument: str) -> dict:
    """Analyse one timeframe. `df` holds complete candles only."""
    if len(df) < MIN_BARS:
        return {"ok": False, "reason": f"Only {len(df)} complete candles; need {MIN_BARS}.", "bars": len(df)}
    close = df["close"]
    pip = pip_size(instrument)
    a = atr(df)
    atr_now = float(a.iloc[-1])
    swings = find_swings(df, 3, 3)
    zones = sr_zones(swings[-40:], atr_now)
    price = float(close.iloc[-1])
    st = structure_trend(swings)
    reg = regime(df)
    m = macd(close)
    hist = m["hist"].dropna()
    cross = None
    if len(hist) > 3:
        if hist.iloc[-1] > 0 and (hist.iloc[-4:-1] <= 0).any():
            cross = "bullish"
        elif hist.iloc[-1] < 0 and (hist.iloc[-4:-1] >= 0).any():
            cross = "bearish"
    e20, e50, e200 = ema(close, 20).iloc[-1], ema(close, 50).iloc[-1], ema(close, 200).iloc[-1]
    adx_series = adx(df)["adx"]

    score = 0.0
    score += {"up": 1, "down": -1}.get(st["trend"], 0)
    score += {"up": 1, "down": -1}.get(reg.get("direction"), 0)
    score += 0.5 if price > e50 else -0.5
    score += 0.5 if price > e200 else -0.5
    bias = "bullish" if score >= 2 else "bearish" if score <= -2 else "neutral"

    lv = nearest_levels(zones, price)
    clean_zone = lambda z: None if z is None else {k: _f(z[k]) for k in ("low", "high", "mid")} | {"touches": z["touches"]}  # noqa: E731
    return {
        "ok": True, "bars": len(df), "last_time": df.index[-1].isoformat(), "close": _f(price),
        "bias": bias, "bias_score": score,
        "structure": {**st, "last_swing_high": _f(st.get("last_swing_high")), "last_swing_low": _f(st.get("last_swing_low"))},
        "break_of_structure": break_of_structure(df, swings),
        "regime": reg,
        "adx_rising": bool(len(adx_series.dropna()) > 4 and adx_series.iloc[-1] > adx_series.iloc[-4]),
        "rsi": _f(rsi(close).iloc[-1], 1),
        "macd_hist": _f(m["hist"].iloc[-1], 7), "macd_cross": cross,
        "atr": _f(atr_now), "atr_pips": round(atr_now / pip, 1),
        # Size of the last candle and of the last 5 candles' move, in ATRs (1.0 = a normal candle's range).
        "last_range_atr": _f((float(df["high"].iloc[-1]) - float(df["low"].iloc[-1])) / atr_now, 2) if atr_now > 0 else None,
        "move_5_atr": _f((price - float(close.iloc[-6])) / atr_now, 2) if atr_now > 0 and len(close) > 6 else None,
        "volatility": volatility_state(a),
        "bb_width": _f(bollinger(close)["width"].iloc[-1], 5),
        "ema": {"ema20": _f(e20), "ema50": _f(e50), "ema200": _f(e200)},
        "zones": [clean_zone(z) for z in sorted(zones, key=lambda z: z["mid"])],
        "support": clean_zone(lv["support"]), "resistance": clean_zone(lv["resistance"]),
        "inside_zone": clean_zone(lv["inside_zone"]),
    }


def _tf_analysis(db: Session, instrument: str, tf: str) -> dict:
    s = get_settings()
    key = (instrument, tf)
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < min(s.analysis_cache_seconds, CACHE_CAP.get(tf, 10 ** 9)):
            return hit[1]
    res = market.get_candles(db, instrument, tf, BARS)
    df = bars_to_frame(res["candles"])
    if not df.empty:
        df = df[df["complete"]]
    out = analyse_frame(df, instrument)
    out["data"] = {"live": res["live"], "source": res["source"],
                   "quality_ok": bool(res["quality"]["ok"]) if res.get("quality") else None,
                   "warning": res.get("warning")}
    with _lock:
        _cache[key] = (time.monotonic(), out)
    return out


def alignment(tfs: dict) -> str:
    b = [tfs[t].get("bias") if tfs[t].get("ok") else None for t in TIMEFRAMES]
    if None in b:
        return "insufficient_data"
    if b[0] == b[1] == b[2] and b[0] != "neutral":
        return f"aligned_{b[0]}"
    if b[0] == b[1] and b[0] != "neutral":
        return f"higher_tf_{b[0]}"
    return "mixed"


def summary_text(instrument: str, tfs: dict, align: str) -> str:
    """Plain-English explanation built only from the numbers above (no AI, no guessing)."""
    name = instrument.replace("_", "/")
    if align == "insufficient_data":
        return f"Not enough clean data to analyse {name} yet."
    parts = []
    labels = {"D": "Daily", "H4": "4-hour", "H1": "1-hour"}
    for t in TIMEFRAMES:
        a = tfs[t]
        reg = a["regime"]["regime"]
        parts.append(f"{labels[t]}: {a['bias']} bias, {reg} market (ADX {a['regime']['adx']}), RSI {a['rsi']}.")
    head = {
        "aligned_bullish": f"{name} is bullish on all three timeframes.",
        "aligned_bearish": f"{name} is bearish on all three timeframes.",
        "higher_tf_bullish": f"{name}: daily and 4-hour lean bullish; the 1-hour does not agree yet.",
        "higher_tf_bearish": f"{name}: daily and 4-hour lean bearish; the 1-hour does not agree yet.",
        "mixed": f"{name}: timeframes disagree, so direction is unclear.",
    }[align]
    return " ".join([head] + parts)


def analyse_instrument(db: Session, instrument: str) -> dict:
    tfs = {tf: _tf_analysis(db, instrument, tf) for tf in TIMEFRAMES}
    align = alignment(tfs)
    return {"instrument": instrument, "timeframes": tfs, "alignment": align,
            "summary": summary_text(instrument, tfs, align)}


# ---- Shared cache for the dashboard screens (scan, Market Intelligence, briefing) ----
# These screens look at every pair at once. On a small server that is minutes of work, so the screens share one
# recent result per pair instead of each redoing it. The trading engine never uses this cache.
_display: dict[str, tuple[float, dict]] = {}
_display_locks: dict[str, threading.Lock] = {}
_display_guard = threading.Lock()


def analyse_for_display(db: Session, instrument: str) -> dict:
    max_age = get_settings().display_cache_seconds
    with _display_guard:
        lock = _display_locks.setdefault(instrument, threading.Lock())
    with lock:  # a second screen asking for the same pair waits for the first one's answer
        hit = _display.get(instrument)
        if hit and time.monotonic() - hit[0] < max_age:
            return hit[1]
        out = analyse_instrument(db, instrument)
        _display[instrument] = (time.monotonic(), out)
        return out


def clear_display_cache():
    with _display_guard:
        _display.clear()


def ladder(db: Session, instrument: str, tfs: tuple) -> dict:
    """Bias, regime and volatility on each requested timeframe, highest first, plus a plain-English read of
    where they agree. Built only from candle maths (no AI)."""
    tfs = tuple(t for t in LADDER if t in tfs)
    rows = {t: _tf_analysis(db, instrument, t) for t in tfs}
    ok = [t for t in tfs if rows[t].get("ok")]
    biases = [rows[t]["bias"] for t in ok]
    bull, bear = biases.count("bullish"), biases.count("bearish")
    higher = [rows[t]["bias"] for t in ok if t in ("W", "D", "H4")]
    lower = [rows[t]["bias"] for t in ok if t not in ("W", "D", "H4")]
    name = instrument.replace("_", "/")
    if not ok:
        verdict, text = "insufficient_data", f"Not enough clean data to analyse {name}."
    elif bull == len(ok) or bear == len(ok):
        side = "bullish" if bull else "bearish"
        verdict, text = f"aligned_{side}", f"{name} is {side} on every timeframe checked ({len(ok)})."
    else:
        hb = max(set(higher), key=higher.count) if higher else None
        lb = max(set(lower), key=lower.count) if lower else None
        if hb and hb != "neutral" and lb and lb not in (hb, "neutral"):
            verdict = "pullback_" + hb
            text = (f"{name}: the bigger picture is {hb}, but the shorter timeframes are moving the other way "
                    f"— a pullback inside the {hb} trend, or the start of a turn.")
        elif hb and hb != "neutral":
            verdict, text = "higher_" + hb, f"{name}: higher timeframes lean {hb}; shorter ones are not clear yet."
        else:
            verdict, text = "mixed", f"{name}: timeframes disagree, so direction is unclear. Standing aside is a valid choice."
    out = []
    for t in tfs:
        a = rows[t]
        row = {"timeframe": t, "label": LABELS[t], "ok": bool(a.get("ok")), "reason": a.get("reason"),
               "data": a.get("data")}
        if a.get("ok"):
            row |= {"bias": a["bias"], "bias_score": a["bias_score"], "regime": a["regime"].get("regime"),
                    "trend_direction": a["regime"].get("direction"), "adx": a["regime"].get("adx"),
                    "rsi": a["rsi"], "atr_pips": a["atr_pips"], "volatility": a["volatility"].get("state"),
                    "structure": a["structure"].get("trend"), "last_time": a["last_time"],
                    "support": a["support"], "resistance": a["resistance"]}
        out.append(row)
    return {"instrument": instrument, "timeframes": out, "verdict": verdict, "summary": text,
            "bullish": bull, "bearish": bear, "checked": len(ok)}
