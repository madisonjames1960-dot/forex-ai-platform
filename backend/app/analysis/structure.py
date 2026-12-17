"""Market structure: swing points, HH/HL/LH/LL, breaks of structure, support/resistance zones, regime.

Swing points are only confirmed once `right` later candles exist, so nothing here looks into the future.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.analysis.indicators import adx, atr, ema


@dataclass
class Swing:
    index: int
    time: pd.Timestamp
    price: float
    kind: str  # "high" | "low"


def find_swings(df: pd.DataFrame, left: int = 3, right: int = 3) -> list[Swing]:
    highs, lows = df["high"].to_numpy(), df["low"].to_numpy()
    out: list[Swing] = []
    for i in range(left, len(df) - right):
        # Strictly beyond the bars on the left, at least equal to the bars on the right:
        # with equal highs (a flat top) the first candle is the swing point.
        if highs[i] > highs[i - left:i].max() and highs[i] >= highs[i + 1:i + right + 1].max():
            out.append(Swing(i, df.index[i], float(highs[i]), "high"))
        if lows[i] < lows[i - left:i].min() and lows[i] <= lows[i + 1:i + right + 1].min():
            out.append(Swing(i, df.index[i], float(lows[i]), "low"))
    return out


def structure_trend(swings: list[Swing]) -> dict:
    """Compare the last two swing highs and last two swing lows."""
    hs = [s for s in swings if s.kind == "high"][-2:]
    ls = [s for s in swings if s.kind == "low"][-2:]
    if len(hs) < 2 or len(ls) < 2:
        return {"trend": "unclear", "highs": None, "lows": None}
    high_label = "HH" if hs[1].price > hs[0].price else "LH"
    low_label = "HL" if ls[1].price > ls[0].price else "LL"
    if high_label == "HH" and low_label == "HL":
        trend = "up"
    elif high_label == "LH" and low_label == "LL":
        trend = "down"
    else:
        trend = "mixed"
    return {"trend": trend, "highs": high_label, "lows": low_label,
            "last_swing_high": hs[1].price, "last_swing_low": ls[1].price}


def break_of_structure(df: pd.DataFrame, swings: list[Swing], lookback: int = 10) -> str | None:
    """Did a recent close break the most recent confirmed swing high/low?"""
    if not swings:
        return None
    closes = df["close"].to_numpy()
    last_high = next((s for s in reversed(swings) if s.kind == "high"), None)
    last_low = next((s for s in reversed(swings) if s.kind == "low"), None)
    start = max(0, len(df) - lookback)
    for i in range(len(df) - 1, start - 1, -1):
        if last_high and i > last_high.index and closes[i] > last_high.price:
            return "bullish"
        if last_low and i > last_low.index and closes[i] < last_low.price:
            return "bearish"
    return None


def sr_zones(swings: list[Swing], atr_value: float, max_zones: int = 8) -> list[dict]:
    """Group nearby swing prices into zones. A zone with more touches is stronger."""
    if not swings or not np.isfinite(atr_value) or atr_value <= 0:
        return []
    width = 0.5 * atr_value
    zones: list[dict] = []
    for s in sorted(swings, key=lambda x: x.price):
        if zones and s.price - zones[-1]["high"] <= width:
            z = zones[-1]
            z["high"] = max(z["high"], s.price)
            z["prices"].append(s.price)
            z["last_index"] = max(z["last_index"], s.index)
        else:
            zones.append({"low": s.price, "high": s.price, "prices": [s.price], "last_index": s.index})
    out = []
    for z in zones:
        out.append({"low": z["low"], "high": z["high"], "mid": float(np.mean(z["prices"])),
                    "touches": len(z["prices"]), "last_index": z["last_index"]})
    out.sort(key=lambda z: (z["touches"], z["last_index"]), reverse=True)
    return out[:max_zones]


def nearest_levels(zones: list[dict], price: float) -> dict:
    above = sorted([z for z in zones if z["low"] > price], key=lambda z: z["low"])
    below = sorted([z for z in zones if z["high"] < price], key=lambda z: -z["high"])
    inside = [z for z in zones if z["low"] <= price <= z["high"]]
    return {"resistance": above[0] if above else None, "support": below[0] if below else None,
            "inside_zone": inside[0] if inside else None}


def volatility_state(atr_series: pd.Series, window: int = 100) -> dict:
    a = atr_series.dropna().iloc[-window:]
    if len(a) < 20:
        return {"state": "unknown", "percentile": None}
    pct = float((a < a.iloc[-1]).mean() * 100)
    state = "low" if pct < 25 else "high" if pct > 80 else "normal"
    return {"state": state, "percentile": round(pct)}


def regime(df: pd.DataFrame) -> dict:
    """Trend vs range, from ADX, the EMA50 slope and price vs EMA50/200."""
    close = df["close"]
    a = adx(df)
    e50, e200 = ema(close, 50), ema(close, 200)
    adx_now = a["adx"].iloc[-1]
    slope = (e50.iloc[-1] - e50.iloc[-6]) if len(e50.dropna()) > 6 else np.nan
    if not np.isfinite(adx_now):
        return {"regime": "unknown", "adx": None, "direction": None}
    direction = None
    if np.isfinite(slope):
        direction = "up" if slope > 0 and a["plus_di"].iloc[-1] > a["minus_di"].iloc[-1] else \
                    "down" if slope < 0 and a["minus_di"].iloc[-1] > a["plus_di"].iloc[-1] else None
    if adx_now >= 25 and direction:
        reg = "trending"
    elif adx_now < 20:
        reg = "ranging"
    else:
        reg = "transitional"
    return {"regime": reg, "adx": round(float(adx_now), 1), "direction": direction,
            "above_ema50": bool(close.iloc[-1] > e50.iloc[-1]) if np.isfinite(e50.iloc[-1]) else None,
            "above_ema200": bool(close.iloc[-1] > e200.iloc[-1]) if np.isfinite(e200.iloc[-1]) else None}


__all__ = ["find_swings", "structure_trend", "break_of_structure", "sr_zones", "nearest_levels",
           "volatility_state", "regime", "atr"]
