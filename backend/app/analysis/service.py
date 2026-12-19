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

TIMEFRAMES = ("D", "H4", "H1")
BARS = 300
MIN_BARS = 220  # EMA200 + margin

_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_lock = threading.Lock()


def clear_cache():
    with _lock:
        _cache.clear()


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
        if hit and time.monotonic() - hit[0] < s.analysis_cache_seconds:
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
