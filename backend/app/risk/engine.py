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


@dataclass(frozen=True)
class Proposal:
    instrument: str
    direction: int  # +1 buy / -1 sell
    stop: float
    target: float | None
    strategy: str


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
    open_positions: tuple = ()  # (instrument, direction, notional_usd)
    # What the open trades could still lose from here if every one of them hit its stop (USD, >= 0).
    open_risk_usd: float = 0.0


@dataclass(frozen=True)
class Controls:
    mode: str
    new_trades_enabled: bool
    emergency_stop: bool
    broker_ok: bool = True
    broker_note: str = ""


@dataclass(frozen=True)
class MarketState:
    market_open: bool
    active_sessions: frozenset
    news_known: bool
    news_blocking: tuple = ()  # titles of high-impact events inside the block window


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
        stop_dist = (entry - p.stop) * d
        add("Stop side", stop_dist > 0, f"Stop {p.stop} must be {'below' if d == 1 else 'above'} entry {entry}.")
        add("Stop distance", stop_dist >= lim.min_stop_pips * pip, f"Stop is {stop_dist / pip:.1f} pips away (minimum {lim.min_stop_pips}).")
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
