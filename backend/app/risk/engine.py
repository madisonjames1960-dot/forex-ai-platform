"""Independent risk engine.

Deterministic rules only. Nothing here imports AI code, and nothing can switch a check off except the
owner changing settings by hand (audited). The engine does its own maths: it takes the entry price from
the live bid/ask and computes the position size itself; it never trusts sizes or prices from a proposal.

Every check is run and reported (pass/fail with detail), so a rejection always says exactly why.
"""
import math
from dataclasses import dataclass, field

from app.analysis.conditions import MAX_SPREAD_PIPS
from app.market_data.instruments import pip_size


@dataclass(frozen=True)
class Limits:
    risk_per_trade_pct: float = 0.5
    max_daily_loss_pct: float = 1.0
    max_weekly_loss_pct: float = 3.0
    max_drawdown_pct: float = 8.0
    max_open_positions: int = 3
    max_positions_per_currency: int = 2
    min_reward_risk: float = 1.0
    min_stop_pips: float = 5.0
    max_leverage: float = 10.0
    block_when_calendar_unknown: bool = True
    allowed_sessions: tuple = ("Sydney", "Tokyo (Asian)", "London", "New York")
    enabled_instruments: tuple = ()  # empty = no instrument filter (tests); the app always passes the user's list
    max_total_risk_pct: float = 2.0       # all open trades' risk to their stops + this trade, as % of equity
    max_correlated_risk_pct: float = 1.0  # same, but only trades that lean the same way on a shared currency/metal
    max_slippage_stop_pct: float = 25.0   # price may move at most this % of the stop distance since the signal
    min_stop_atr: float = 0.5             # stop must be at least this many ATRs away (0 = off)
    disabled_strategies: tuple = ()       # strategies switched off everywhere
    weekend_cutoff_hours: float = 4.0     # no new trades this close to Friday's close (0 = off)


@dataclass(frozen=True)
class Proposal:
    instrument: str
    direction: int  # +1 buy / -1 sell
    stop: float
    target: float | None
    strategy: str
    ref_price: float | None = None  # price when the signal was made (signal bar close)
    atr: float | None = None        # ATR(14) of the signal timeframe, in price units
    limit_entry: float | None = None  # limit order: the trade can only open at this price (sized and checked from it)


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    stale: bool
    tradeable: bool
    quote_usd: float | None = None  # USD per 1 unit of the quote currency (needed for crosses like EUR_GBP)


@dataclass(frozen=True)
class Spec:
    """What the broker allows for this instrument, in units of the base currency/metal."""
    min_units: float = 1
    unit_step: float = 1
    max_units: float | None = None
    available: bool = True
    note: str = ""


@dataclass(frozen=True)
class AccountState:
    balance: float
    equity: float
    peak_equity: float
    day_pnl: float  # realised + unrealised since the trading day began (17:00 New York)
    day_start_equity: float
    week_pnl: float
    week_start_equity: float
    open_positions: tuple = ()  # (instrument, direction, notional_usd[, risk_to_stop_usd])
    # What the open trades could still lose from here if every one of them hit its stop (USD, >= 0).
    open_risk_usd: float = 0.0
    # Losing-streak pauses worked out from the trade history: account-wide, and per strategy {key: message}.
    streak_pause: str | None = None
    strategy_pauses: tuple = ()  # ((strategy, message), ...)


@dataclass(frozen=True)
class Controls:
    mode: str
    new_trades_enabled: bool
    emergency_stop: bool
    broker_ok: bool = True
    broker_note: str = ""
    real_money: bool = False      # the order would go to a real-money account
    demo_ok: bool = True          # this strategy+pair has a good enough demo record for real money
    demo_note: str = ""


@dataclass(frozen=True)
class MarketState:
    market_open: bool
    active_sessions: frozenset
    news_known: bool
    news_blocking: tuple = ()  # titles of high-impact events inside the block window
    hours_to_weekend: float | None = None  # hours until Friday's close (17:00 New York)


@dataclass
class RiskResult:
    approved: bool
    units: int = 0
    entry: float | None = None
    risk_usd: float = 0.0
    checks: list = field(default_factory=list)

    @property
    def failed(self) -> list:
        return [c for c in self.checks if not c["passed"]]

    def summary(self) -> str:
        if self.approved:
            return f"Approved: {self.units} units, risking ${self.risk_usd:.2f}."
        return "Rejected: " + "; ".join(c["detail"] for c in self.failed)


def legs(instrument: str, direction: int) -> dict:
    """Which way a trade leans on each currency/metal: buying EUR_USD is long EUR (+1) and short USD (-1)."""
    base, quote = instrument.split("_")
    return {base: direction, quote: -direction}


def correlated(instrument: str, direction: int, open_positions) -> list:
    """Open trades that lean the same way as this one on at least one shared currency/metal
    (e.g. buy EUR_USD and buy GBP_USD are both short USD, so they win or lose together)."""
    mine = legs(instrument, direction)
    return [x for x in open_positions
            if any(mine.get(c) == s for c, s in legs(x[0], x[1]).items())]


class NoUsdRate(ValueError):
    """A pair without USD (e.g. EUR_GBP) can't be valued because no fresh conversion price is known."""


def _quote_rate(instrument: str, price: float, rate: float | None) -> float:
    q = instrument.split("_")[1]
    if q == "USD":
        return 1.0
    if instrument.startswith("USD_"):
        return 1.0 / price
    if rate:
        return rate
    from app.market_data import rates
    r = rates.quote_usd(q)
    if r is None:
        raise NoUsdRate(f"No fresh {q}/USD price to value {instrument.replace('_', '/')} in dollars.")
    return r


def usd(instrument: str, quote_amount: float, price: float, rate: float | None = None) -> float:
    """An amount in the instrument's quote currency, in US dollars. `rate` = USD per 1 quote-currency unit."""
    return quote_amount * _quote_rate(instrument, price, rate)


def notional_usd(instrument: str, units: float, price: float, rate: float | None = None) -> float:
    """Value of `units` of the base currency/metal in US dollars."""
    if instrument.startswith("USD_"):
        return float(units)
    return units * price * _quote_rate(instrument, price, rate)


def evaluate(p: Proposal, q: Quote | None, acct: AccountState, lim: Limits, ctl: Controls, mkt: MarketState,
             spec: Spec | None = None) -> RiskResult:
    checks = []

    def add(name, passed, detail):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    inst, d = p.instrument, p.direction
    pip = pip_size(inst)

    # --- switches ---
    add("Emergency stop", not ctl.emergency_stop, "Emergency stop is ON." if ctl.emergency_stop else "Off.")
    add("Mode", ctl.mode in ("paper", "live"), f"Mode is {ctl.mode.replace('_', ' ')}; orders are not allowed." if ctl.mode not in ("paper", "live") else f"{ctl.mode} mode.")
    add("New trades", ctl.new_trades_enabled, "New trades are switched off." if not ctl.new_trades_enabled else "Allowed.")
    add("Broker", ctl.broker_ok, ctl.broker_note or ("Connected." if ctl.broker_ok else "Broker not reachable."))

    if ctl.real_money:
        add("Demo record", ctl.demo_ok, ctl.demo_note or ("Good demo record." if ctl.demo_ok else "No demo record yet."))
    if acct.streak_pause:
        add("Losing streak", False, acct.streak_pause)
    sp = dict(acct.strategy_pauses).get(p.strategy)
    if sp:
        add("Strategy losing streak", False, sp)
    if p.strategy in lim.disabled_strategies:
        add("Strategy switched on", False, f"Strategy {p.strategy} is switched off.")
    if lim.enabled_instruments:
        on = inst in lim.enabled_instruments
        add("Instrument switched on", on, "Yes." if on else f"{inst.replace('_', '/')} is switched off in your instrument list.")

    # --- market and data ---
    add("Market hours", mkt.market_open, "Market is closed." if not mkt.market_open else "Open.")
    if q is None:
        add("Live price", False, "No live price.")
    else:
        add("Live price", not q.stale and q.tradeable and q.ask >= q.bid > 0,
            "Price is stale or not tradeable." if (q.stale or not q.tradeable) else "Fresh.")
        sp = (q.ask - q.bid) / pip
        mx = MAX_SPREAD_PIPS.get(inst, 2.5)
        add("Spread", sp <= mx, f"Spread {sp:.1f} pips (limit {mx}).")
    if lim.weekend_cutoff_hours and mkt.hours_to_weekend is not None and mkt.hours_to_weekend < lim.weekend_cutoff_hours:
        add("Weekend", False, f"Only {mkt.hours_to_weekend:.1f} h to Friday's close (no new trades in the last "
                              f"{lim.weekend_cutoff_hours:g} h: prices can jump past stops over the weekend).")
    sess_ok = bool(mkt.active_sessions & set(lim.allowed_sessions))
    add("Session", sess_ok, f"Active sessions {sorted(mkt.active_sessions) or 'none'}; allowed {list(lim.allowed_sessions)}.")
    if mkt.news_blocking:
        add("News", False, f"High-impact event nearby: {mkt.news_blocking[0]}.")
    elif not mkt.news_known and lim.block_when_calendar_unknown:
        add("News", False, "Economic calendar not connected, so news risk is unknown (setting blocks trading).")
    else:
        add("News", True, "No high-impact event nearby." if mkt.news_known else "Calendar unknown (allowed by setting).")

    # --- loss limits ---
    day_limit = acct.day_start_equity * lim.max_daily_loss_pct / 100
    add("Daily loss", acct.day_pnl > -day_limit, f"Today {acct.day_pnl:+.2f} USD (limit -{day_limit:.2f}).")
    week_limit = acct.week_start_equity * lim.max_weekly_loss_pct / 100
    add("Weekly loss", acct.week_pnl > -week_limit, f"This week {acct.week_pnl:+.2f} USD (limit -{week_limit:.2f}).")
    dd = (1 - acct.equity / acct.peak_equity) * 100 if acct.peak_equity > 0 else 0
    add("Drawdown", dd < lim.max_drawdown_pct, f"Drawdown {dd:.2f}% (limit {lim.max_drawdown_pct}%).")

    # --- exposure ---
    add("Open positions", len(acct.open_positions) < lim.max_open_positions,
        f"{len(acct.open_positions)} open (limit {lim.max_open_positions}).")
    same_pair = [x for x in acct.open_positions if x[0] == inst]
    add("One per pair", not same_pair, f"Already a position on {inst.replace('_', '/')}." if same_pair else "None on this pair.")
    for ccy in inst.split("_"):
        n = sum(1 for x in acct.open_positions if ccy in x[0].split("_"))
        add(f"{ccy} exposure", n < lim.max_positions_per_currency, f"{n} open positions use {ccy} (limit {lim.max_positions_per_currency}).")

    # --- the trade itself (engine's own maths) ---
    units, risk_usd, entry = 0, 0.0, None
    if q is not None and q.ask >= q.bid > 0:
        entry = q.ask if d == 1 else q.bid
        if p.limit_entry is not None:
            live = entry
            entry = p.limit_entry
            add("Limit price", (live - entry) * d > 0,
                f"Limit {entry} is {'below' if d == 1 else 'above'} the live price {live}: the order waits for price to come back."
                if (live - entry) * d > 0 else f"Price ({live}) is already past the limit {entry}: the setup is gone.")
        stop_dist = (entry - p.stop) * d
        add("Stop side", stop_dist > 0, f"Stop {p.stop} must be {'below' if d == 1 else 'above'} entry {entry}.")
        add("Stop distance", stop_dist >= lim.min_stop_pips * pip, f"Stop is {stop_dist / pip:.1f} pips away (minimum {lim.min_stop_pips}).")
        if lim.min_stop_atr and p.atr:
            k = stop_dist / p.atr
            add("Stop vs volatility", k >= lim.min_stop_atr - 1e-9,
                f"Stop is {k:.2f}× ATR away (minimum {lim.min_stop_atr}×); tighter stops get hit by normal noise.")
        if p.ref_price and stop_dist > 0 and p.limit_entry is None:  # a limit order can't fill worse than its price
            moved = (entry - p.ref_price) * d  # positive = price ran away from us since the signal
            pct = moved / stop_dist * 100
            add("Price moved since signal", pct <= lim.max_slippage_stop_pct,
                f"Entry is {moved / pip:+.1f} pips from the signal price ({pct:.0f}% of the stop; limit {lim.max_slippage_stop_pct:.0f}%).")
        if p.target is None:
            add("Target", False, "No take-profit set.")
        else:
            reward = (p.target - entry) * d
            rr = reward / stop_dist if stop_dist > 0 else 0
            add("Reward:risk", reward > 0 and rr >= lim.min_reward_risk, f"Reward:risk {rr:.2f} (minimum {lim.min_reward_risk}).")
        if spec is not None and not spec.available:
            add("Instrument", False, spec.note or "Your broker does not offer this instrument.")
        if stop_dist > 0:
            budget = acct.equity * lim.risk_per_trade_pct / 100
            sp = spec or Spec()
            try:
                per_unit = usd(inst, stop_dist, p.stop, q.quote_usd)          # USD lost per unit if the stop is hit
                unit_value = notional_usd(inst, 1, entry, q.quote_usd)        # USD value of one unit
            except NoUsdRate as e:
                add("USD value", False, f"{e} Trade blocked rather than guessed.")
                per_unit = unit_value = None
            if per_unit:
                step = sp.unit_step or 1
                units = math.floor(budget / per_unit / step + 1e-9) * step   # always round DOWN: never more risk
                used = sum(x[2] for x in acct.open_positions)
                free = acct.equity * lim.max_leverage - used
                if units * unit_value > free:
                    units = max(0, math.floor(free / unit_value / step + 1e-9) * step)
                if sp.max_units:
                    units = min(units, sp.max_units)
                units = _clean(units)
                risk_usd = units * per_unit
                # Loss room: today's (and this week's) result, plus what the open trades could still lose at their
                # stops, plus this trade's risk, must stay inside the limits. So even if every stop is hit, the
                # limit holds (only a price jump past a stop can break it).
                day_room = day_limit + acct.day_pnl - acct.open_risk_usd
                week_room = week_limit + acct.week_pnl - acct.open_risk_usd
                add("Daily loss room", risk_usd <= day_room + 1e-9,
                    f"Room left today ${max(day_room, 0):.2f} after open trades' risk ${acct.open_risk_usd:.2f}; this trade risks ${risk_usd:.2f}.")
                add("Weekly loss room", risk_usd <= week_room + 1e-9,
                    f"Room left this week ${max(week_room, 0):.2f}; this trade risks ${risk_usd:.2f}.")
                cap = acct.equity * lim.max_total_risk_pct / 100
                add("Total open risk", acct.open_risk_usd + risk_usd <= cap + 1e-9,
                    f"Open trades risk ${acct.open_risk_usd:.2f} + this ${risk_usd:.2f} (limit ${cap:.2f}, {lim.max_total_risk_pct}%).")
                corr = correlated(inst, d, acct.open_positions)
                corr_risk = sum((x[3] if len(x) > 3 else 0.0) for x in corr)
                ccap = acct.equity * lim.max_correlated_risk_pct / 100
                names = ", ".join(f"{'buy' if x[1] == 1 else 'sell'} {x[0].replace('_', '/')}" for x in corr) or "none"
                add("Correlated risk", corr_risk + risk_usd <= ccap + 1e-9,
                    f"Same-direction trades ({names}) risk ${corr_risk:.2f} + this ${risk_usd:.2f} (limit ${ccap:.2f}, {lim.max_correlated_risk_pct}%).")
                min_units = max(sp.min_units or 1, 1e-12)
                if units < min_units:
                    add("Size", False, f"Too small: your {lim.risk_per_trade_pct}% risk (${budget:.2f}) allows {units:g} units, but the "
                                       f"broker's minimum is {min_units:g}. Rejected — the risk is never raised to fit.")
                else:
                    add("Size", True, f"{units:g} units, risking ${risk_usd:.2f} ({lim.risk_per_trade_pct}% limit ${budget:.2f}).")
                notional = units * unit_value
                add("Margin", units >= min_units and notional <= free + 1e-6,
                    f"Notional ${notional:,.0f}; free at {lim.max_leverage}:1 is ${max(free, 0):,.0f}.")

    ok = all(c["passed"] for c in checks)
    return RiskResult(ok, units if ok else 0, entry, round(risk_usd, 2) if ok else 0.0, checks)


def _clean(units: float):
    """Whole numbers stay ints (OANDA units); fractions (e.g. 0.01-lot gold) keep a tidy float."""
    r = round(units, 8)
    return int(r) if float(r).is_integer() else r
