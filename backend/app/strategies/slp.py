"""SLP: Structure, Liquidity, POI (smart money concepts), coded from the owner's rulebook
("SLP strategy rulebook for trading bots", Dec 21 2026). Defaults are the rulebook's starting values.

Runs on finished 15-minute candles. The 4-hour candles are built from them and used only after they close.
Buy side (sell is the exact mirror, done by flipping prices):
  S  4-hour bias is bullish: the last confirmed swing high was broken by a close, and no close since below
     the protected low (the swing low before that break). Neutral or bearish means no buys.
  L  a sell-side pool is swept: price trades below it, and a candle closes back above within K candles
     (no close back = a breakout: the pool is deleted). Pools: last 4-hour swing low, equal 4-hour lows,
     previous day low (day starts 17:00 New York), Asian low (20:00-00:00 New York).
  shift  within M candles a close breaks the last confirmed 15-minute swing high from before the sweep low,
     with displacement (a candle body >= 1.0 x ATR(14), or a fair value gap) in that move.
  P  the last bearish candle between the sweep low and the shift (the order block; else the first fair value
     gap). Valid only if untouched and its top is in the discount half of sweep low -> shift high.
  Order: buy limit at the zone top. Stop below the sweep low - (0.1 x ATR + spread). Target: the first
     buy-side pool at least 2R away (none = no trade). Fills only in London 02:00-05:00 or New York
     07:00-10:00 New York time; cancelled when that window ends, the target is reached first, a candle closes
     below the zone, or the 4-hour bias stops being bullish. No new orders Friday after 12:00 New York, or when
     the spread is above 2 x its usual level for that hour.
Not modelled in the Lab: the news blackout and the daily/weekly loss limits (the live risk engine applies them).
"""
from bisect import bisect_left

import numpy as np
import pandas as pd

from app.analysis.indicators import atr
from app.analysis.structure import find_swings
from app.strategies.base import Cond, Signal, Strategy

NY = "America/New_York"
WINDOWS = ((2, 5), (7, 10))  # New York hours: London open, New York open


def _swings(high: np.ndarray, low: np.ndarray, n: int) -> list[tuple[int, str, float]]:
    df = pd.DataFrame({"high": high, "low": low})
    return [(s.index, s.kind, s.price) for s in find_swings(df, n, n)]


def _h4(df: pd.DataFrame, ny: pd.DatetimeIndex):
    """4-hour candles aligned to the 17:00 New York day. Returns the H4 frame and, for each 15-minute bar,
    how many H4 candles are complete at its close."""
    hrs = (ny.hour.to_numpy() + 7) % 24  # hours since 17:00 New York
    day = (ny - pd.Timedelta(hours=17)).normalize()
    bucket = day.strftime("%Y%m%d").astype(int).to_numpy() * 10 + hrs // 4
    # last 15-minute bar of each bucket; the newest bucket counts only if its last quarter-hour is there
    last_done = bool(hrs[-1] % 4 == 3 and ny.minute[-1] == 45) if len(ny) else False
    change = np.r_[bucket[1:] != bucket[:-1], last_done]
    ends = np.flatnonzero(change)
    if len(ends) == 0:
        return pd.DataFrame(columns=["open", "high", "low", "close"]), np.zeros(len(df), int), ends
    starts = np.r_[0, ends[:-1] + 1]
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    o = df["open"].to_numpy()
    h4 = pd.DataFrame({"open": o[starts], "high": np.maximum.reduceat(h, starts), "low": np.minimum.reduceat(l, starts),
                       "close": c[ends]})
    done = np.zeros(len(df), int)
    done[ends] = 1
    return h4, np.cumsum(done), ends


def _bias(h4: pd.DataFrame, n: int) -> np.ndarray:
    """+1 bullish / 0 neutral after each H4 close (index = H4 candle). Long side only; the caller flips prices."""
    hi, lo, cl = h4["high"].to_numpy(), h4["low"].to_numpy(), h4["close"].to_numpy()
    events = sorted((idx + n, kind, price) for idx, kind, price in _swings(hi, lo, n))
    out = np.zeros(len(h4), int)
    last_sh = last_sl = np.nan
    sh_broken = False
    bias, protected = 0, np.nan
    k = 0
    for j in range(len(h4)):
        while k < len(events) and events[k][0] <= j:
            _, kind, price = events[k]
            if kind == "high":
                last_sh, sh_broken = price, False
            else:
                last_sl = price
            k += 1
        if bias == 1 and np.isfinite(protected) and cl[j] < protected:
            bias = 0
        if np.isfinite(last_sh) and not sh_broken and cl[j] > last_sh:
            bias, protected, sh_broken = 1, last_sl, True
        out[j] = bias
    return out


def _side(df: pd.DataFrame, ny: pd.DatetimeIndex, p: dict, spread: np.ndarray, block: np.ndarray) -> dict:
    """Finds buy setups. For sells the caller passes flipped prices (high -> -low ...)."""
    n_bars = len(df)
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    a15 = atr(df).to_numpy()
    N, K, M = int(p["swing_n"]), int(p["sweep_k"]), int(p["mss_m"])

    h4, h4_done, h4_end = _h4(df, ny)
    bias_h4 = _bias(h4, N)
    a4 = atr(h4).to_numpy()
    bias = np.where(h4_done > 0, bias_h4[np.clip(h4_done - 1, 0, None)], 0)

    # confirmed swings: H4 (pools/targets) and 15m (structure shift reference)
    sw4 = sorted((h4_end[min(idx + N, len(h4) - 1)] if idx + N < len(h4) else n_bars, kind, price)
                 for idx, kind, price in _swings(h4["high"].to_numpy(), h4["low"].to_numpy(), N))
    sw15 = sorted((idx + N, idx, kind, price) for idx, kind, price in _swings(h, l, N))

    # previous day (17:00 New York) and Asian range (20:00-00:00 New York) levels, known only once complete
    ny_h = ny.hour.to_numpy()
    tday = (ny - pd.Timedelta(hours=17)).normalize()
    prev_lo, prev_hi, asia_lo, asia_hi = (np.full(n_bars, np.nan) for _ in range(4))
    d_lo = d_hi = np.nan
    pd_lo = pd_hi = a_lo = a_hi = np.nan
    run_alo = run_ahi = np.nan
    cur_day = None
    for i in range(n_bars):
        if tday[i] != cur_day:
            if cur_day is not None:
                pd_lo, pd_hi = d_lo, d_hi
            cur_day, d_lo, d_hi = tday[i], l[i], h[i]
        else:
            d_lo, d_hi = min(d_lo, l[i]), max(d_hi, h[i])
        if 20 <= ny_h[i] <= 23:
            if i == 0 or not 20 <= ny_h[i - 1] <= 23:
                run_alo, run_ahi = l[i], h[i]
            else:
                run_alo, run_ahi = min(run_alo, l[i]), max(run_ahi, h[i])
        elif i > 0 and 20 <= ny_h[i - 1] <= 23:
            a_lo, a_hi = run_alo, run_ahi  # the Asian range just finished
        prev_lo[i], prev_hi[i], asia_lo[i], asia_hi[i] = pd_lo, pd_hi, a_lo, a_hi

    # session windows: for each bar, the window the NEXT bar belongs to (start, end) or the next one ahead
    in_win = np.zeros(n_bars, bool)
    for a, b in WINDOWS:
        in_win |= (ny_h >= a) & (ny_h < b)
    win_end = np.full(n_bars, -1)
    nxt_start, nxt_end = np.full(n_bars, -1), np.full(n_bars, -1)
    s = e = -1
    for i in range(n_bars - 1, -1, -1):
        if in_win[i]:
            if i == n_bars - 1 or not in_win[i + 1]:
                e = i
            win_end[i] = e
            s = i
            nxt_start[i], nxt_end[i] = s, e
        else:
            nxt_start[i], nxt_end[i] = s, e

    sig_dir = np.zeros(n_bars, int)
    entry, stop, target, invalid = (np.full(n_bars, np.nan) for _ in range(4))
    act_from, expires = np.full(n_bars, -1), np.full(n_bars, -1)
    reason = np.empty(n_bars, dtype=object)
    last_sweep = np.full(n_bars, -1)      # explanation only: bar of the newest sweep seen so far
    sweep_name = np.empty(n_bars, dtype=object)

    used: set = set()          # pools already swept or broken
    breaches: dict = {}        # pool key -> (first breach bar, level, name)
    sweeps: list = []          # dicts: bar, low, low_i, name
    k4 = k15 = 0
    sl4: list = []             # confirmed H4 swing lows (price) newest last
    sh4: list = []
    sh15_i: list = []          # confirmed 15m swing highs: swing index (increasing) and price
    sh15_p: list = []

    for i in range(n_bars):
        while k4 < len(sw4) and sw4[k4][0] <= i:
            _, kind, price = sw4[k4]
            (sh4 if kind == "high" else sl4).append(price)
            k4 += 1
        while k15 < len(sw15) and sw15[k15][0] <= i:
            _, idx, kind, price = sw15[k15]
            if kind == "high":
                sh15_i.append(idx)
                sh15_p.append(price)
            k15 += 1
        if not np.isfinite(a15[i]) or h4_done[i] < 20:
            continue
        a4i = a4[max(h4_done[i] - 1, 0)]
        tol = p["eq_tol"] * a4i if np.isfinite(a4i) else 0.0

        # L: sell-side pools for buys
        pools = []
        if sl4:
            pools.append(("4-hour swing low", sl4[-1]))
        recent = sl4[-10:]
        for x in range(len(recent)):
            grp = [y for y in recent if abs(y - recent[x]) <= tol]
            if len(grp) >= 2:
                pools.append(("equal lows", min(grp)))
        if np.isfinite(prev_lo[i]):
            pools.append(("previous day low", prev_lo[i]))
        if np.isfinite(asia_lo[i]):
            pools.append(("Asian low", asia_lo[i]))

        for name, lvl in pools:
            key = (name, round(lvl, 6))
            if key in used:
                continue
            if key not in breaches and l[i] < lvl:
                breaches[key] = (i, lvl, name)
        for key, (b, lvl, name) in list(breaches.items()):
            if c[i] > lvl:
                low_i = b + int(np.argmin(l[b:i + 1]))
                sweeps.append({"bar": i, "low": l[low_i], "low_i": low_i, "name": name, "lvl": lvl})
                used.add(key)
                del breaches[key]
            elif i - b + 1 >= K:  # no close back above within K candles: breakout, pool deleted
                used.add(key)
                del breaches[key]
        if sweeps:
            last_sweep[i], sweep_name[i] = sweeps[-1]["bar"], sweeps[-1]["name"]
        elif i > 0:
            last_sweep[i], sweep_name[i] = last_sweep[i - 1], sweep_name[i - 1]

        # structure shift after a sweep, then the POI
        sweeps = [sw for sw in sweeps if i - sw["bar"] <= M]
        for sw in list(sweeps):
            r = bisect_left(sh15_i, sw["low_i"])  # swing highs formed before the sweep low
            if r == 0 or c[i] <= sh15_p[r - 1] or i <= sw["low_i"]:
                continue
            sweeps.remove(sw)  # one shift per sweep
            lo_i = sw["low_i"]
            leg = range(lo_i, i + 1)
            body_ok = any(abs(c[j] - o[j]) >= p["disp_body"] * a15[j] for j in leg if np.isfinite(a15[j]))
            fvgs = [j for j in range(lo_i + 2, i + 1) if h[j - 2] < l[j]]
            if not (body_ok or fvgs):
                continue
            mss_high = h[lo_i:i + 1].max()
            bears = [j for j in range(lo_i, i) if c[j] < o[j]]
            if bears:
                ob = bears[-1]
                z_top, z_low, after, kind = h[ob], l[ob], ob + 1, "order block"
            elif fvgs:
                f = fvgs[0]
                z_top, z_low, after, kind = l[f], h[f - 2], f + 1, "fair value gap"
            else:
                continue
            if kind == "order block":
                # the zone counts from when price first left it; a return after that uses it up
                left = [j for j in range(after, i + 1) if l[j] > z_top]
                if not left:
                    continue
                after = left[0] + 1
            if after <= i and l[after:i + 1].min() <= z_top:
                continue  # price already traded back into the zone
            if z_top > (sw["low"] + mss_high) / 2:
                continue  # not in the discount half
            if bias[i] != 1 or block[i] or sig_dir[i]:
                continue
            ent = z_top if p.get("entry", "top") == "top" else (z_top + z_low) / 2
            stp = sw["low"] - (p["stop_buf"] * a15[i] + spread[i])
            risk = ent - stp
            if risk <= 0:
                continue
            need = ent + p["rr"] * risk
            highs = list(sh4[-10:])
            for x in range(len(highs)):
                grp = [y for y in highs if abs(y - highs[x]) <= tol]
                if len(grp) >= 2:
                    highs.append(max(grp))
            highs += [v for v in (prev_hi[i], asia_hi[i]) if np.isfinite(v)]
            # only liquidity still waiting above price: levels already run during the shift don't count
            tps = sorted(v for v in highs if v >= need and v > mss_high)
            if not tps:
                continue  # no liquidity far enough away: skip
            if i + 1 < n_bars and in_win[i + 1]:
                af, ex = i + 1, win_end[i + 1]
            elif i + 1 < n_bars and nxt_start[i + 1] >= 0:
                af, ex = nxt_start[i + 1], nxt_end[i + 1]
            else:
                af, ex = i + 1, i + 1  # end of data: the order can only fill on the next bar
            sig_dir[i], entry[i], stop[i], target[i] = 1, ent, stp, tps[0]
            invalid[i] = max(z_low, sw["low"])
            act_from[i], expires[i] = af, ex
            reason[i] = (f"{sw['name'].capitalize()} swept, structure shifted up, buy limit at the {kind} "
                         f"(4-hour bias bullish)")
    return {"dir": sig_dir, "entry": entry, "stop": stop, "target": target, "invalid": invalid,
            "from": act_from, "exp": expires, "reason": reason, "bias": bias,
            "last_sweep": last_sweep, "sweep_name": sweep_name}


class SLP(Strategy):
    stop_adds_spread = True  # the rulebook's stop buffer is 0.1 x ATR + spread (live: today's spread is added)

    def prepare(self, df, p):
        ny = df.index.tz_convert(NY)
        n = len(df)
        spread = df["spread"].to_numpy(dtype=float) if "spread" in df else np.zeros(n)
        spread = np.where(np.isfinite(spread) & (spread > 0), spread, 0.0)
        # no new orders: Friday after 12:00 New York, or spread above 2 x its usual level for that hour
        hour = ny.hour.to_numpy()
        block = (ny.weekday.to_numpy() == 4) & (hour >= 12)
        if spread.any():
            s = pd.Series(np.where(spread > 0, spread, np.nan), index=df.index)
            usual = s.groupby(hour).transform(lambda x: x.shift(1).rolling(20 * 4, min_periods=8).median()).to_numpy()
            block |= np.isfinite(usual) & (spread > 2 * usual)
        buy = _side(df, ny, p, spread, block)
        flipped = pd.DataFrame({"open": -df["open"], "high": -df["low"], "low": -df["high"], "close": -df["close"]},
                               index=df.index)
        sell = _side(flipped, ny, p, spread, block)
        return {"buy": buy, "sell": sell}

    def signal(self, i, a, p):
        b, s = a["buy"], a["sell"]
        if b["dir"][i] and s["dir"][i]:
            return None  # both sides at once: unclear, skip
        if b["dir"][i]:
            x, d, f = b, 1, 1.0
        elif s["dir"][i]:
            x, d, f = s, -1, -1.0
        else:
            return None
        reason = str(x["reason"][i])
        if d == -1:
            reason = (reason.replace("lows", "highs").replace("low", "high").replace("shifted up", "shifted down")
                      .replace("buy limit", "sell limit").replace("bullish", "bearish"))
        return Signal(d, f * float(x["stop"][i]), f * float(x["target"][i]), reason,
                      entry=f * float(x["entry"][i]), active_from=int(x["from"][i]), expires=int(x["exp"][i]),
                      invalid_close=f * float(x["invalid"][i]))

    def conditions(self, i, a, p):
        M = int(p["mss_m"])
        out = {}
        for side, x, other in (("buy", a["buy"], a["sell"]), ("sell", a["sell"], a["buy"])):
            up = side == "buy"
            ls = int(x["last_sweep"][i])
            fresh = ls >= 0 and i - ls <= M
            name = str(x["sweep_name"][i] or "liquidity")
            if not up:
                name = name.replace("lows", "highs").replace("low", "high")
            out[side] = [
                Cond(f"4-hour bias {'bullish' if up else 'bearish'}", bool(x["bias"][i] == 1)),
                Cond(f"{'Sell' if up else 'Buy'}-side liquidity swept in the last {M} candles", bool(fresh),
                     f"{name} swept {i - ls} candles ago" if fresh else "no recent sweep"),
                Cond("Structure shift with displacement, untouched zone in the "
                     f"{'discount' if up else 'premium'} half and a target at least {p['rr']}R away",
                     bool(x["dir"][i] and not other["dir"][i]),
                     "the limit order waits at the zone; it fills only in the London or New York open (02:00-05:00, 07:00-10:00 New York time)"),
            ]
        return out

    def invalidation(self, side, i, a, p):
        return f"Cancelled if the 4-hour bias stops being {'bullish' if side == 1 else 'bearish'} or a candle closes beyond the zone."

    def order_window(self, t):
        """Live trading: when an order made at `t` (UTC, a candle's close) may fill: (from, until) in UTC. Inside a
        window: from now until it ends. Otherwise the next London or New York open (weekdays, New York time)."""
        from datetime import datetime as _dt, time as _time, timedelta as _td
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(NY)
        local = t.astimezone(tz)
        for k in range(8):
            day = (local + _td(days=k)).date()
            if day.weekday() >= 5:
                continue
            for a, b in WINDOWS:
                start = _dt.combine(day, _time(a), tz)
                end = _dt.combine(day, _time(b), tz)
                if local < end:
                    return max(local, start).astimezone(t.tzinfo), end.astimezone(t.tzinfo)
        raise ValueError("no trading window found")

    def keep_pending(self, i, a, p, sig):
        return bool((a["buy"] if sig.direction == 1 else a["sell"])["bias"][i] == 1)


SLP_STRATEGY = SLP(
    "slp", "SLP (structure, liquidity, POI)", "1.0",
    "Smart money: 4-hour trend, a liquidity sweep, a 15-minute structure shift, then a limit order at the order "
    "block. Coded from the owner's SLP rulebook. 15-minute candles; fills only in the London and New York opens.",
    {"swing_n": 3, "eq_tol": 0.1, "sweep_k": 3, "mss_m": 20, "disp_body": 1.0, "stop_buf": 0.1, "rr": 2.0,
     "entry": "top"},
    {"swing_n": [3, 4], "rr": [2.0, 2.5]},
    timeframe="M15", warmup=1200)
