"""The seven starting strategies. Change a strategy's logic -> bump its version.

Every strategy decides at the close of bar i, using only data up to bar i. Entries happen at the
next bar's open inside the engine. Stops are always set; targets are a multiple (rr) of the risk.
"""
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.analysis.indicators import adx, atr, bollinger, ema, macd, rsi
from app.strategies.base import Signal, Strategy, confirmed_swings, ok

LONDON = ZoneInfo("Europe/London")


def _rr_signal(direction: int, entry_ref: float, stop: float, rr: float, reason: str, max_bars=None) -> Signal | None:
    risk = (entry_ref - stop) * direction
    if not np.isfinite(risk) or risk <= 0:
        return None
    return Signal(direction, stop, entry_ref + direction * rr * risk, reason, max_bars)


class TrendFollowing(Strategy):
    def prepare(self, df, p):
        c = df["close"]
        return {"o": df["open"].to_numpy(), "h": df["high"].to_numpy(), "l": df["low"].to_numpy(), "c": c.to_numpy(),
                "ef": ema(c, p["ema_fast"]).to_numpy(), "es": ema(c, p["ema_slow"]).to_numpy(),
                "et": ema(c, p["ema_trend"]).to_numpy(), "atr": atr(df).to_numpy()}

    def signal(self, i, a, p):
        c, ef, es, et, at = a["c"][i], a["ef"][i], a["es"][i], a["et"][i], a["atr"][i]
        if not ok(c, ef, es, et, at):
            return None
        if c > et and es > et and ef > es and a["l"][i] <= ef < c and c > a["o"][i]:
            return _rr_signal(1, c, c - p["atr_stop"] * at, p["rr"], "Uptrend pullback to fast EMA, bullish close")
        if c < et and es < et and ef < es and a["h"][i] >= ef > c and c < a["o"][i]:
            return _rr_signal(-1, c, c + p["atr_stop"] * at, p["rr"], "Downtrend pullback to fast EMA, bearish close")
        return None


class Breakout(Strategy):
    def prepare(self, df, p):
        n = p["lookback"]
        ad = adx(df)["adx"]
        return {"c": df["close"].to_numpy(), "atr": atr(df).to_numpy(), "adx": ad.to_numpy(),
                "hi": df["high"].rolling(n).max().shift(1).to_numpy(),  # previous n bars, excluding bar i
                "lo": df["low"].rolling(n).min().shift(1).to_numpy()}

    def signal(self, i, a, p):
        c, at, hi, lo, ad = a["c"][i], a["atr"][i], a["hi"][i], a["lo"][i], a["adx"][i]
        if i < 3 or not ok(c, at, hi, lo, ad, a["adx"][i - 3]) or ad < p["adx_min"] or ad <= a["adx"][i - 3]:
            return None
        if c > hi:
            return _rr_signal(1, c, c - p["atr_stop"] * at, p["rr"], f"Close above {p['lookback']}-bar high, ADX rising")
        if c < lo:
            return _rr_signal(-1, c, c + p["atr_stop"] * at, p["rr"], f"Close below {p['lookback']}-bar low, ADX rising")
        return None


class Momentum(Strategy):
    def prepare(self, df, p):
        c = df["close"]
        return {"c": c.to_numpy(), "atr": atr(df).to_numpy(), "hist": macd(c)["hist"].to_numpy(),
                "rsi": rsi(c).to_numpy(), "e50": ema(c, 50).to_numpy()}

    def signal(self, i, a, p):
        c, at, h0, h1, r, e = a["c"][i], a["atr"][i], a["hist"][i], a["hist"][i - 1], a["rsi"][i], a["e50"][i]
        if not ok(c, at, h0, h1, r, e):
            return None
        if h0 > 0 >= h1 and r > 50 and c > e:
            return _rr_signal(1, c, c - p["atr_stop"] * at, p["rr"], "MACD turned up, RSI > 50, above EMA50", p["max_bars"])
        if h0 < 0 <= h1 and r < 50 and c < e:
            return _rr_signal(-1, c, c + p["atr_stop"] * at, p["rr"], "MACD turned down, RSI < 50, below EMA50", p["max_bars"])
        return None


class MeanReversion(Strategy):
    def prepare(self, df, p):
        c = df["close"]
        bb = bollinger(c, 20, p["bb_k"])
        return {"c": c.to_numpy(), "atr": atr(df).to_numpy(), "adx": adx(df)["adx"].to_numpy(),
                "rsi": rsi(c).to_numpy(), "mid": bb["mid"].to_numpy(), "up": bb["upper"].to_numpy(),
                "dn": bb["lower"].to_numpy()}

    def signal(self, i, a, p):
        c, at, ad, r, mid, up, dn = (a[k][i] for k in ("c", "atr", "adx", "rsi", "mid", "up", "dn"))
        if not ok(c, at, ad, r, mid, up, dn) or ad >= p["adx_max"]:
            return None
        if c < dn and r < p["rsi_level"] and mid > c:
            return Signal(1, c - p["atr_stop"] * at, mid, "Ranging market, below lower band, RSI oversold", p["max_bars"])
        if c > up and r > 100 - p["rsi_level"] and mid < c:
            return Signal(-1, c + p["atr_stop"] * at, mid, "Ranging market, above upper band, RSI overbought", p["max_bars"])
        return None


class PriceAction(Strategy):
    def prepare(self, df, p):
        c = df["close"]
        return {"o": df["open"].to_numpy(), "h": df["high"].to_numpy(), "l": df["low"].to_numpy(), "c": c.to_numpy(),
                "atr": atr(df).to_numpy(), "e50": ema(c, 50).to_numpy(), **confirmed_swings(df, 3)}

    def signal(self, i, a, p):
        o, h, l, c = a["o"], a["h"], a["l"], a["c"]
        at, e_now, e_prev = a["atr"][i], a["e50"][i], a["e50"][i - 5]
        if i < 5 or not ok(at, e_now, e_prev):
            return None
        bull = c[i] > o[i] and c[i - 1] < o[i - 1] and c[i] >= o[i - 1] and o[i] <= c[i - 1]
        bear = c[i] < o[i] and c[i - 1] > o[i - 1] and c[i] <= o[i - 1] and o[i] >= c[i - 1]
        zone = p["zone_atr"] * at
        if bull and e_now > e_prev and ok(a["sl1"][i]) and abs(l[i] - a["sl1"][i]) <= zone:
            return _rr_signal(1, c[i], min(l[i], l[i - 1]) - 0.2 * at, p["rr"], "Bullish engulfing at support in uptrend")
        if bear and e_now < e_prev and ok(a["sh1"][i]) and abs(h[i] - a["sh1"][i]) <= zone:
            return _rr_signal(-1, c[i], max(h[i], h[i - 1]) + 0.2 * at, p["rr"], "Bearish engulfing at resistance in downtrend")
        return None


class MarketStructure(Strategy):
    def prepare(self, df, p):
        return {"c": df["close"].to_numpy(), "atr": atr(df).to_numpy(), **confirmed_swings(df, p["swing"])}

    def signal(self, i, a, p):
        c, cp, at = a["c"][i], a["c"][i - 1], a["atr"][i]
        sh1, sh2, sl1, sl2 = (a[k][i] for k in ("sh1", "sh2", "sl1", "sl2"))
        if not ok(c, cp, at, sh1, sh2, sl1, sl2):
            return None
        if sh1 > sh2 and sl1 > sl2 and c > sh1 >= cp:
            stop = sl1 - 0.25 * at
            if 0.5 * at <= c - stop <= 4 * at:
                return _rr_signal(1, c, stop, p["rr"], "Uptrend (HH/HL) and close broke the last swing high")
        if sh1 < sh2 and sl1 < sl2 and c < sl1 <= cp:
            stop = sh1 + 0.25 * at
            if 0.5 * at <= stop - c <= 4 * at:
                return _rr_signal(-1, c, stop, p["rr"], "Downtrend (LH/LL) and close broke the last swing low")
        return None


class LondonBreakout(Strategy):
    """Breakout of the Asian-session range during the first London hours. One trade per day, out by 17:00 London."""

    def prepare(self, df, p):
        local = df.index.tz_convert(LONDON)
        hour, day = local.hour.to_numpy(), np.array(local.date)
        n = len(df)
        h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
        at = atr(df).to_numpy()
        ah, al = np.full(n, np.nan), np.full(n, np.nan)
        first_up, first_dn = np.zeros(n, bool), np.zeros(n, bool)
        cur_day, rh, rl, taken = None, -np.inf, np.inf, False
        for i in range(n):
            if day[i] != cur_day:
                cur_day, rh, rl, taken = day[i], -np.inf, np.inf, False
            if hour[i] < 7:  # Asian range builds 00:00-07:00 London time, bar by bar
                rh, rl = max(rh, h[i]), min(rl, l[i])
            elif np.isfinite(rh) and np.isfinite(rl):
                ah[i], al[i] = rh, rl
                if 7 <= hour[i] < 11 and not taken and np.isfinite(at[i]):
                    buf = p["buffer_atr"] * at[i]
                    if c[i] > rh + buf:
                        first_up[i], taken = True, True
                    elif c[i] < rl - buf:
                        first_dn[i], taken = True, True
        return {"c": c, "atr": at, "ah": ah, "al": al, "up": first_up, "dn": first_dn, "hour": hour}

    def signal(self, i, a, p):
        c, at, ah, al = a["c"][i], a["atr"][i], a["ah"][i], a["al"][i]
        if not ok(c, at, ah, al):
            return None
        rng = ah - al
        if not (0.5 * at <= rng <= 3 * at):
            return None
        bars_left = max(1, 17 - int(a["hour"][i]) - 1)  # H1 bars until 17:00 London
        mid = (ah + al) / 2
        if a["up"][i]:
            return _rr_signal(1, c, mid, p["rr"], "Close above the Asian range in early London", bars_left)
        if a["dn"][i]:
            return _rr_signal(-1, c, mid, p["rr"], "Close below the Asian range in early London", bars_left)
        return None


STRATEGIES: dict[str, Strategy] = {s.key: s for s in [
    TrendFollowing("trend_following", "Trend following", "1.0",
                   "Trades pullbacks to the 20 EMA when the 20/50/200 EMAs are stacked in one direction.",
                   {"ema_fast": 20, "ema_slow": 50, "ema_trend": 200, "atr_stop": 2.0, "rr": 2.0},
                   {"atr_stop": [1.5, 2.0, 2.5], "rr": [1.5, 2.0, 3.0]}),
    Breakout("breakout", "Breakout", "1.0",
             "Buys a close above the highest high of the last N bars (sells below the lowest low) when ADX is rising.",
             {"lookback": 20, "adx_min": 20, "atr_stop": 1.5, "rr": 2.0},
             {"lookback": [20, 40, 55], "rr": [1.5, 2.0, 3.0]}),
    Momentum("momentum", "Momentum", "1.0",
             "Enters when the MACD histogram flips with RSI and the 50 EMA agreeing. Time exit after 48 bars.",
             {"atr_stop": 1.5, "rr": 2.0, "max_bars": 48},
             {"atr_stop": [1.0, 1.5, 2.0], "rr": [1.5, 2.0, 3.0]}),
    MeanReversion("mean_reversion", "Mean reversion", "1.0",
                  "In low-ADX ranges, fades closes outside the Bollinger Band with stretched RSI; target is the middle band.",
                  {"bb_k": 2.0, "rsi_level": 30, "adx_max": 20, "atr_stop": 1.5, "max_bars": 24},
                  {"bb_k": [2.0, 2.5], "rsi_level": [25, 30], "atr_stop": [1.0, 1.5]}),
    PriceAction("price_action", "Price action", "1.0",
                "Engulfing candle at a confirmed swing level, in the direction of the 50 EMA slope.",
                {"zone_atr": 0.5, "rr": 2.0},
                {"zone_atr": [0.5, 1.0], "rr": [1.5, 2.0, 3.0]}),
    MarketStructure("market_structure", "Market structure", "1.0",
                    "With higher highs and higher lows, buys the break of the last swing high (mirror for downtrends).",
                    {"swing": 3, "rr": 2.0},
                    {"swing": [3, 5], "rr": [1.5, 2.0, 3.0]}),
    LondonBreakout("london_breakout", "London session breakout", "1.0",
                   "Trades the first break of the Asian-session range between 07:00 and 11:00 London time; exits by 17:00.",
                   {"buffer_atr": 0.1, "rr": 1.5},
                   {"buffer_atr": [0.0, 0.1, 0.25], "rr": [1.0, 1.5, 2.0]}),
]}

from app.strategies.slp import SLP_STRATEGY  # noqa: E402  (15-minute strategy; its own file)

STRATEGIES[SLP_STRATEGY.key] = SLP_STRATEGY
