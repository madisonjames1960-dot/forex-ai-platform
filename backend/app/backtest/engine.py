"""Bar-by-bar backtest engine.

Rules (all chosen to be honest, not flattering):
- A signal is read at the close of bar i; the trade opens at the OPEN of bar i+1.
- Buys fill at the ask and sells at the bid: mid price +/- half the spread, plus slippage against you.
  The real spread of each candle is used when known, otherwise a typical spread for the pair.
- Stops and targets are checked on every bar. If one bar touches both, the STOP is assumed to fill first.
- If a bar opens beyond the stop (a gap), the fill is at that worse open price.
  If it opens beyond the target, the fill is only the target price (no bonus from lucky gaps).
- Position size = fixed % of current equity at risk, capped by maximum leverage.
- Profit is converted to a USD account (exact for the 7 majors).
- One position at a time per strategy and pair.
- Limit orders (signals with `entry`): fill only when price trades THROUGH the limit (the ask below a buy
  limit, the bid above a sell limit), at the limit price. They wait from `active_from` to `expires`, and are
  cancelled if the zone is touched before they are active, the target is reached first, a candle closes beyond
  `invalid_close`, or the strategy says the setup is gone. On the bar a limit fills, only the stop is checked
  (never the target), so a fill-and-reverse candle always counts as the worse case.
"""
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from app.market_data.instruments import pip_size
from app.strategies.base import Strategy

# Conservative typical spreads (pips) used only when a candle has no recorded spread.
from app.market_data.instruments import CATALOGUE as _CAT

TYPICAL_SPREAD_PIPS = {k: v.typical_spread_pips for k, v in _CAT.items()}


@dataclass
class Costs:
    slippage_pips: float = 0.5
    commission_per_100k: float = 0.0  # USD per side per 100k units (OANDA standard pricing is spread-only)
    commission_per_lot: float = 0.0   # USD per side per standard lot (100k units for FX, 100 oz for gold, 5,000 oz silver)
    spread_multiplier: float = 1.0
    # Overnight financing (swap), charged per rollover (≈17:00 New York; Wednesday counts 3 for the weekend).
    # Real swap differs by broker, pair and direction and can even be paid to you; 0 = not modelled.
    # The cost stress test uses a deliberately pessimistic charge to show how much overnight holding matters.
    swap_pips_per_night: float = 0.0


@dataclass
class AccountSettings:
    start_equity: float = 10_000.0
    risk_pct: float = 0.5
    max_leverage: float = 20.0


@dataclass
class Trade:
    direction: int
    entry_time: str
    exit_time: str
    entry: float
    exit: float
    stop: float
    target: float | None
    units: int
    risk_usd: float
    pnl_usd: float
    r: float
    exit_reason: str
    bars: int
    cost_usd: float
    entry_hour_utc: int
    reason: str
    nights: int = 0          # rollovers held through (Wednesday = 3)
    swap_usd: float = 0.0    # financing charged (only when Costs.swap_pips_per_night > 0)


@dataclass
class Result:
    trades: list[Trade]
    equity: pd.Series  # equity (realised + open P/L at close) per bar in the tested window
    skipped: int  # signals not taken (e.g. price gapped past the stop before entry)


def _usd(instrument: str, quote_amount: float, price: float) -> float:
    """Convert an amount in the quote currency to USD (USD account). Pairs with USD are exact. Crosses
    (e.g. EUR_GBP) use today's conversion price — an approximation, stated in the Lab results."""
    q = instrument.split("_")[1]
    if q == "USD":
        return quote_amount
    if instrument.startswith("USD_"):
        return quote_amount / price
    return quote_amount * cross_rate(q)


def cross_rate(currency: str) -> float:
    from app.market_data import rates
    r = rates.quote_usd(currency)
    if r is None:
        from app.market_data import service
        try:
            service.get_prices()
        except Exception:
            pass
        r = rates.quote_usd(currency)
    if r is None:
        raise ValueError(f"No live {currency}/USD price to convert results to dollars. Try again when prices load.")
    return r


def rollovers(t0, t1) -> int:
    """Rollovers (21:00 UTC, close to 17:00 New York) between entry and exit. Wednesday's counts 3 (weekend)."""
    if t1 <= t0:
        return 0
    n = 0
    day = pd.Timestamp(t0).normalize()
    while day <= pd.Timestamp(t1):
        roll = day + pd.Timedelta(hours=21)
        if pd.Timestamp(t0) < roll <= pd.Timestamp(t1) and roll.weekday() < 5:
            n += 3 if roll.weekday() == 2 else 1
        day += pd.Timedelta(days=1)
    return n


def run(df: pd.DataFrame, arrays: dict, strategy: Strategy, params: dict, instrument: str,
        costs: Costs = Costs(), account: AccountSettings = AccountSettings(),
        start: int = 0, end: int | None = None) -> Result:
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    pip = pip_size(instrument)
    default_spread = TYPICAL_SPREAD_PIPS.get(instrument, 2.0) * pip
    spread = df["spread"].to_numpy(dtype=float) if "spread" in df else np.full(len(df), np.nan)
    spread = np.where(np.isfinite(spread) & (spread > 0), spread, default_spread) * costs.spread_multiplier
    slip = costs.slippage_pips * pip
    from app.market_data.instruments import CATALOGUE
    contract = CATALOGUE[instrument].contract_size if instrument in CATALOGUE else 100_000
    times = df.index
    end = len(df) if end is None else min(end, len(df))
    start = max(start, strategy.warmup, 1)

    equity = account.start_equity
    eq_curve = np.full(end - start, np.nan) if end > start else np.array([])
    trades: list[Trade] = []
    skipped = 0
    pos = None  # dict for the open position
    pending = None  # signal waiting for next bar's open
    limit = None  # limit order waiting to fill
    fill_bar = -1

    def close_pos(i: int, price: float, reason: str):
        nonlocal equity, pos
        d = pos["dir"]
        pnl_quote = (price - pos["entry"]) * d * pos["units"]
        pnl = _usd(instrument, pnl_quote, price)
        commission = (costs.commission_per_100k * pos["units"] / 100_000
                      + costs.commission_per_lot * pos["units"] / contract) * 2
        pnl -= commission
        nights = rollovers(times[pos["i"]], times[i])
        swap = _usd(instrument, costs.swap_pips_per_night * pip * pos["units"] * nights, price) if nights else 0.0
        pnl -= swap
        equity += pnl
        trades.append(Trade(d, times[pos["i"]].isoformat(), times[i].isoformat(), round(pos["entry"], 6),
                            round(price, 6), round(pos["stop"], 6), None if pos["target"] is None else round(pos["target"], 6),
                            pos["units"], round(pos["risk"], 2), round(pnl, 2), round(pnl / pos["risk"], 3), reason,
                            i - pos["i"] + 1, round(pos["cost"] + commission + swap, 2), times[pos["i"]].hour, pos["reason"],
                            nights, round(swap, 2)))
        pos = None

    def open_pos(i: int, sig, entry: float, half: float) -> bool:
        nonlocal pos, skipped
        d = sig.direction
        risk_per_unit_quote = (entry - sig.stop) * d
        if risk_per_unit_quote <= 0 or (sig.target is not None and (sig.target - entry) * d <= 0):
            skipped += 1
            return False
        risk_usd = equity * account.risk_pct / 100
        per_unit_usd = _usd(instrument, risk_per_unit_quote, sig.stop)
        units = int(risk_usd / per_unit_usd)
        notional_usd = units * entry if instrument.endswith("_USD") else units
        max_units = int(equity * account.max_leverage / (entry if instrument.endswith("_USD") else 1))
        if notional_usd > equity * account.max_leverage:
            units = max_units
        if units < 1:
            skipped += 1
            return False
        cost_quote = (half + slip) * units * 2
        pos = {"dir": d, "entry": entry, "stop": sig.stop, "target": sig.target, "units": units, "i": i,
               "risk": units * per_unit_usd, "cost": _usd(instrument, cost_quote, entry),
               "max_bars": sig.max_bars, "reason": sig.reason}
        return True

    for i in range(start, end):
        half = spread[i] / 2
        # 0) a waiting limit order: fill when the ask (buy) / bid (sell) trades through the limit price
        if limit is not None and pos is None:
            d, px = limit.direction, limit.entry
            ask_low, bid_high = l[i] + half, h[i] - half
            touched = ask_low < px if d == 1 else bid_high > px
            active = limit.active_from is None or i >= limit.active_from
            if touched and not active:
                limit = None  # the zone was used before the order could fill: no longer an untouched POI
                skipped += 1
            elif touched:
                sig, limit = limit, None
                # a candle that opens beyond the limit fills at that better open, never better than the stop
                fill = min(px, o[i] + half) if d == 1 else max(px, o[i] - half)
                if open_pos(i, sig, fill, half):
                    fill_bar = i

        # 1) open a pending order at this bar's open
        if pending is not None and pos is None:
            sig = pending
            pending = None
            d = sig.direction
            entry = o[i] + d * (half + slip)  # buy at ask (+slip), sell at bid (-slip)
            risk_per_unit_quote = (entry - sig.stop) * d
            if risk_per_unit_quote <= 0 or (sig.target is not None and (sig.target - entry) * d <= 0):
                skipped += 1  # price already beyond stop/target at the open: the idea is void
            else:
                risk_usd = equity * account.risk_pct / 100
                per_unit_usd = _usd(instrument, risk_per_unit_quote, sig.stop)
                units = int(risk_usd / per_unit_usd)
                notional_usd = units * entry if instrument.endswith("_USD") else units
                max_units = int(equity * account.max_leverage / (entry if instrument.endswith("_USD") else 1))
                if notional_usd > equity * account.max_leverage:
                    units = max_units
                if units < 1:
                    skipped += 1
                else:
                    cost_quote = (half + slip) * units * 2  # entry + typical exit cost
                    pos = {"dir": d, "entry": entry, "stop": sig.stop, "target": sig.target, "units": units, "i": i,
                           "risk": units * per_unit_usd, "cost": _usd(instrument, cost_quote, entry),
                           "max_bars": sig.max_bars, "reason": sig.reason}

        # 2) manage the open position inside this bar
        if pos is not None:
            d = pos["dir"]
            # exit side prices: a long sells at the bid, a short buys at the ask
            eo, eh, el, ec = (x - d * half for x in (o[i], h[i], l[i], c[i]))
            stop, target = pos["stop"], pos["target"]
            if d == 1:
                gap_stop, hit_stop = eo <= stop, el <= stop
                gap_tgt, hit_tgt = target is not None and eo >= target, target is not None and eh >= target
            else:
                gap_stop, hit_stop = eo >= stop, eh >= stop
                gap_tgt, hit_tgt = target is not None and eo <= target, target is not None and el <= target
            if i == fill_bar:  # filled inside this candle: we can't know the order, so only the stop counts
                gap_stop = gap_tgt = hit_tgt = False
            if gap_stop:
                close_pos(i, eo - d * slip, "stop (gap)")
            elif gap_tgt:  # a gap past the target is filled AT the target: we never count luck beyond it
                close_pos(i, target, "target (gap)")
            elif hit_stop:  # checked before target: if both happen in one bar, assume the stop
                close_pos(i, stop - d * slip, "stop")
            elif hit_tgt:
                close_pos(i, target, "target")
            elif pos["max_bars"] and i - pos["i"] + 1 >= pos["max_bars"]:
                close_pos(i, ec - d * slip, "time")

        # 3a) cancel rules for a waiting limit order, checked at this bar's close
        if limit is not None:
            d = limit.direction
            reached_tp = limit.target is not None and ((h[i] - half >= limit.target) if d == 1 else (l[i] + half <= limit.target))
            bad_close = limit.invalid_close is not None and ((c[i] < limit.invalid_close) if d == 1 else (c[i] > limit.invalid_close))
            expired = limit.expires is not None and i >= limit.expires
            if reached_tp or bad_close or expired or not strategy.keep_pending(i, arrays, params, limit):
                limit = None

        # 3) look for a new signal at this bar's close
        if pos is None and pending is None and limit is None and i < end - 1:
            sig = strategy.signal(i, arrays, params)
            if sig is not None:
                if sig.entry is not None:
                    limit = sig
                else:
                    pending = sig

        # mark-to-market equity at the close
        open_pl = 0.0
        if pos is not None:
            px = c[i] - pos["dir"] * half
            open_pl = _usd(instrument, (px - pos["entry"]) * pos["dir"] * pos["units"], px)
        eq_curve[i - start] = equity + open_pl

    if pos is not None:  # close anything still open at the end of the window
        last = end - 1
        close_pos(last, c[last] - pos["dir"] * spread[last] / 2, "end of data")
        eq_curve[-1] = equity

    return Result(trades, pd.Series(eq_curve, index=times[start:end]), skipped)


def trade_dicts(trades: list[Trade]) -> list[dict]:
    return [asdict(t) for t in trades]
