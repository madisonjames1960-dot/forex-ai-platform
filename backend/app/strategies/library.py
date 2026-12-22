"""The seven starting strategies. Change a strategy's logic -> bump its version.

Every strategy decides at the close of bar i, using only data up to bar i. Entries happen at the
next bar's open inside the engine. Stops are always set; targets are a multiple (rr) of the risk.
"""
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.analysis.indicators import adx, atr, bollinger, ema, macd, rsi
from app.strategies.base import Cond, Signal, Strategy, _f, confirmed_swings, ok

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


    def conditions(self, i, a, p):
        if not ok(a["atr"][i]):  # still warming up: nothing to explain
            return None
        c, o, l, h = a["c"][i], a["o"][i], a["l"][i], a["h"][i]
        ef, es, et = a["ef"][i], a["es"][i], a["et"][i]
        return {
            "buy": [Cond("Uptrend: price above the 200 EMA", bool(c > et), f"close {_f(c)}, 200 EMA {_f(et)}"),
                    Cond("EMAs stacked up (20 > 50 > 200)", bool(ef > es > et)),
                    Cond("Pullback touched the 20 EMA and closed above it", bool(l <= ef < c), f"20 EMA {_f(ef)}"),
                    Cond("Bullish candle", bool(c > o))],
            "sell": [Cond("Downtrend: price below the 200 EMA", bool(c < et), f"close {_f(c)}, 200 EMA {_f(et)}"),
                     Cond("EMAs stacked down (20 < 50 < 200)", bool(ef < es < et)),
                     Cond("Pullback touched the 20 EMA and closed below it", bool(h >= ef > c), f"20 EMA {_f(ef)}"),
                     Cond("Bearish candle", bool(c < o))]}

    def invalidation(self, side, i, a, p):
        return f"The trend idea is wrong if price closes {'below' if side == 1 else 'above'} the 200 EMA ({_f(a['et'][i])})."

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


    def conditions(self, i, a, p):
        if not ok(a["atr"][i]):  # still warming up: nothing to explain
            return None
        c, hi, lo, ad = a["c"][i], a["hi"][i], a["lo"][i], a["adx"][i]
        prev = a["adx"][i - 3] if i >= 3 else np.nan
        strong = Cond(f"ADX at least {p['adx_min']} (strong move)", bool(ad >= p["adx_min"]), f"ADX {_f(ad, 3)}")
        rising = Cond("ADX rising (vs 3 candles ago)", bool(i >= 3 and ad > prev), f"{_f(prev, 3)} -> {_f(ad, 3)}")
        return {"buy": [strong, rising, Cond(f"Close above the {p['lookback']}-candle high", bool(c > hi),
                                             f"high {_f(hi)}, close {_f(c)}")],
                "sell": [strong, rising, Cond(f"Close below the {p['lookback']}-candle low", bool(c < lo),
                                              f"low {_f(lo)}, close {_f(c)}")]}

    def invalidation(self, side, i, a, p):
        lvl = a["hi"][i] if side == 1 else a["lo"][i]
        return f"A breakout idea fails if price closes back {'below' if side == 1 else 'above'} {_f(lvl)} or ADX falls."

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


    def conditions(self, i, a, p):
        if not ok(a["atr"][i]):  # still warming up: nothing to explain
            return None
        c, h0, r, e = a["c"][i], a["hist"][i], a["rsi"][i], a["e50"][i]
        h1 = a["hist"][i - 1] if i >= 1 else np.nan
        return {"buy": [Cond("MACD histogram turned up this candle", bool(h0 > 0 >= h1), f"{_f(h1, 3)} -> {_f(h0, 3)}"),
                        Cond("RSI above 50", bool(r > 50), f"RSI {_f(r, 3)}"),
                        Cond("Close above the 50 EMA", bool(c > e), f"50 EMA {_f(e)}")],
                "sell": [Cond("MACD histogram turned down this candle", bool(h0 < 0 <= h1), f"{_f(h1, 3)} -> {_f(h0, 3)}"),
                         Cond("RSI below 50", bool(r < 50), f"RSI {_f(r, 3)}"),
                         Cond("Close below the 50 EMA", bool(c < e), f"50 EMA {_f(e)}")]}

    def invalidation(self, side, i, a, p):
        return f"Momentum fades if MACD turns back {'down' if side == 1 else 'up'} or price crosses the 50 EMA ({_f(a['e50'][i])})."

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


    def conditions(self, i, a, p):
        if not ok(a["atr"][i]):  # still warming up: nothing to explain
            return None
        c, ad, r, up, dn = (a[k][i] for k in ("c", "adx", "rsi", "up", "dn"))
        rng = Cond(f"Ranging market: ADX below {p['adx_max']}", bool(ad < p["adx_max"]), f"ADX {_f(ad, 3)}")
        return {"buy": [rng, Cond("Close below the lower Bollinger band", bool(c < dn), f"band {_f(dn)}, close {_f(c)}"),
                        Cond(f"RSI below {p['rsi_level']} (oversold)", bool(r < p["rsi_level"]), f"RSI {_f(r, 3)}")],
                "sell": [rng, Cond("Close above the upper Bollinger band", bool(c > up), f"band {_f(up)}, close {_f(c)}"),
                         Cond(f"RSI above {100 - p['rsi_level']} (overbought)", bool(r > 100 - p["rsi_level"]), f"RSI {_f(r, 3)}")]}

    def invalidation(self, side, i, a, p):
        return f"The range idea is wrong if ADX rises to {p['adx_max']} or more (a trend has started)."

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


    def conditions(self, i, a, p):
        o, h, l, c = a["o"], a["h"], a["l"], a["c"]
        if i < 5:
            return None
        at, e_now, e_prev = a["atr"][i], a["e50"][i], a["e50"][i - 5]
        bull = c[i] > o[i] and c[i - 1] < o[i - 1] and c[i] >= o[i - 1] and o[i] <= c[i - 1]
        bear = c[i] < o[i] and c[i - 1] > o[i - 1] and c[i] <= o[i - 1] and o[i] >= c[i - 1]
        zone = p["zone_atr"] * at
        sl1, sh1 = a["sl1"][i], a["sh1"][i]
        return {"buy": [Cond("50 EMA rising (vs 5 candles ago)", bool(e_now > e_prev)),
                        Cond(f"Low within {p['zone_atr']} ATR of the last swing low (support)",
                             bool(ok(sl1) and abs(l[i] - sl1) <= zone), f"support {_f(sl1)}, low {_f(l[i])}"),
                        Cond("Bullish engulfing candle", bool(bull))],
                "sell": [Cond("50 EMA falling (vs 5 candles ago)", bool(e_now < e_prev)),
                         Cond(f"High within {p['zone_atr']} ATR of the last swing high (resistance)",
                              bool(ok(sh1) and abs(h[i] - sh1) <= zone), f"resistance {_f(sh1)}, high {_f(h[i])}"),
                         Cond("Bearish engulfing candle", bool(bear))]}

    def invalidation(self, side, i, a, p):
        lvl = a["sl1"][i] if side == 1 else a["sh1"][i]
        return f"Wrong if price closes {'below' if side == 1 else 'above'} the swing level {_f(lvl)}."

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


    def conditions(self, i, a, p):
        if not ok(a["atr"][i]):  # still warming up: nothing to explain
            return None
        if i < 1:
            return None
        c, cp, at = a["c"][i], a["c"][i - 1], a["atr"][i]
        sh1, sh2, sl1, sl2 = (a[k][i] for k in ("sh1", "sh2", "sl1", "sl2"))
        bstop, sstop = sl1 - 0.25 * at, sh1 + 0.25 * at
        return {"buy": [Cond("Uptrend: higher highs and higher lows", bool(sh1 > sh2 and sl1 > sl2),
                             f"highs {_f(sh2)} -> {_f(sh1)}, lows {_f(sl2)} -> {_f(sl1)}"),
                        Cond("This candle closed above the last swing high", bool(c > sh1 >= cp), f"swing high {_f(sh1)}"),
                        Cond("Stop distance between 0.5 and 4 ATR", bool(0.5 * at <= c - bstop <= 4 * at),
                             f"stop {_f(bstop)}")],
                "sell": [Cond("Downtrend: lower highs and lower lows", bool(sh1 < sh2 and sl1 < sl2),
                              f"highs {_f(sh2)} -> {_f(sh1)}, lows {_f(sl2)} -> {_f(sl1)}"),
                         Cond("This candle closed below the last swing low", bool(c < sl1 <= cp), f"swing low {_f(sl1)}"),
                         Cond("Stop distance between 0.5 and 4 ATR", bool(0.5 * at <= sstop - c <= 4 * at),
                              f"stop {_f(sstop)}")]}

    def invalidation(self, side, i, a, p):
        lvl = a["sl1"][i] if side == 1 else a["sh1"][i]
        return f"The {'up' if side == 1 else 'down'}trend ends if price closes {'below' if side == 1 else 'above'} {_f(lvl)}."

class LondonBreakout(Strategy):
    """Breakout of the Asian-session range during the first London hours. One trade per day, out by 17:00 London."""

    def prepare(self, df, p):
        local = df.index.tz_convert(LONDON)
        hour, day = local.hour.to_numpy(), np.array(local.date)
        n = len(df)
        h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
        at = atr(df).to_numpy()
        ah, al = np.full(n, np.nan), np.full(n, np.nan)
        first_up, first_dn, taken_a = np.zeros(n, bool), np.zeros(n, bool), np.zeros(n, bool)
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
            taken_a[i] = taken
        return {"c": c, "atr": at, "ah": ah, "al": al, "up": first_up, "dn": first_dn, "hour": hour, "taken": taken_a}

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


    def conditions(self, i, a, p):
        c, at, ah, al, hr = a["c"][i], a["atr"][i], a["ah"][i], a["al"][i], int(a["hour"][i])
        win = Cond("Inside 07:00-11:00 London time", 7 <= hr < 11, f"now {hr:02d}:00 London")
        rng = ah - al
        size = Cond("Asian range is a normal size (0.5-3 ATR)", bool(ok(c, at, ah, al) and 0.5 * at <= rng <= 3 * at),
                    f"range {_f(rng)}, ATR {_f(at)}")
        done = " (already broken earlier today)" if a["taken"][i] and not (a["up"][i] or a["dn"][i]) else ""
        return {"buy": [win, size, Cond("First close above the Asian high", bool(a["up"][i]), f"high {_f(ah)}{done}")],
                "sell": [win, size, Cond("First close below the Asian low", bool(a["dn"][i]), f"low {_f(al)}{done}")]}

    def invalidation(self, side, i, a, p):
        return "Out by 17:00 London; wrong if price closes back to the middle of the Asian range."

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
