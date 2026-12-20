"""Loads the account, limits and controls the risk engine needs. All values come from the database."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import EquitySnapshot, PaperAccount, Position, RiskSettings, SystemState
from app.risk.engine import AccountState, Controls, Limits, notional_usd, usd

NY = ZoneInfo("America/New_York")


def _one(db: Session, model, **defaults):
    """The signed-in user's row of a one-row-per-user table, made with safe defaults the first time."""
    row = db.scalar(select(model).limit(1))
    if row is None:
        row = model(**defaults)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:  # two requests made it at the same moment: use the other one
            db.rollback()
            row = db.scalar(select(model).limit(1))
        db.refresh(row)
    return row


def system_state(db: Session) -> SystemState:
    return _one(db, SystemState, mode="analysis_only", new_trades_enabled=False, emergency_stop=False, broker="paper")


def risk_settings(db: Session) -> RiskSettings:
    return _one(db, RiskSettings)


def limits(rs: RiskSettings) -> Limits:
    return Limits(float(rs.risk_per_trade_pct), float(rs.max_daily_loss_pct), float(rs.max_weekly_loss_pct),
                  float(rs.max_drawdown_pct), rs.max_open_positions, rs.max_positions_per_currency,
                  float(rs.min_reward_risk), float(rs.min_stop_pips), float(rs.max_leverage),
                  rs.block_when_calendar_unknown, tuple(rs.allowed_sessions or ()),
                  tuple(rs.enabled_instruments or ()), float(rs.max_total_risk_pct), float(rs.max_correlated_risk_pct),
                  float(rs.max_slippage_stop_pct), float(rs.min_stop_atr), tuple(rs.disabled_strategies or ()))


def controls(st: SystemState, broker_ok: bool = True, broker_note: str = "") -> Controls:
    return Controls(st.mode, st.new_trades_enabled, st.emergency_stop, broker_ok, broker_note)


def paper_account(db: Session) -> PaperAccount:
    return _one(db, PaperAccount, starting_balance=10000, balance=10000)


def day_start(now: datetime) -> datetime:
    """The Forex trading day starts at 17:00 New York time."""
    ny = now.astimezone(NY)
    start = ny.replace(hour=17, minute=0, second=0, microsecond=0)
    if ny < start:
        start -= timedelta(days=1)
    return start.astimezone(timezone.utc)


def week_start(now: datetime) -> datetime:
    """The trading week starts Sunday 17:00 New York time."""
    ny = now.astimezone(NY)
    days_back = (ny.weekday() + 1) % 7  # Sunday -> 0
    start = (ny - timedelta(days=days_back)).replace(hour=17, minute=0, second=0, microsecond=0)
    if start > ny:
        start -= timedelta(days=7)
    return start.astimezone(timezone.utc)


def unrealised(pos: Position, quotes: dict) -> float | None:
    q = quotes.get(pos.instrument)
    if not q:
        return None
    px = q["bid"] if pos.direction == 1 else q["ask"]  # price you would close at
    return usd(pos.instrument, (px - float(pos.entry_price)) * pos.direction * pos.units, px)


def risk_to_stop(pos: Position, quotes: dict) -> float:
    """How much more this open trade could lose from the current price if its stop is hit (USD, never negative).
    Without a live price, the trade's full planned risk is used, to be safe."""
    q = quotes.get(pos.instrument)
    if not q:
        return float(pos.risk_usd)
    px = q["bid"] if pos.direction == 1 else q["ask"]
    stop = float(pos.stop)
    return max(0.0, usd(pos.instrument, (px - stop) * pos.direction * pos.units, stop))


def account_state(db: Session, quotes: dict, now: datetime, broker_summary=None) -> tuple[AccountState, dict]:
    """Paper: from the simulated account. OANDA: balance/equity straight from the broker's account summary."""
    broker = system_state(db).broker
    acct = paper_account(db)
    balance = float(broker_summary.balance) if broker_summary else float(acct.balance)
    open_pos = db.scalars(select(Position).where(Position.status == "open", Position.broker == broker)).all()
    upl = 0.0
    missing = []
    opens = []
    open_risk = 0.0
    for p in open_pos:
        r = risk_to_stop(p, quotes)
        open_risk += r
        u = unrealised(p, quotes)
        if u is None:
            missing.append(p.instrument)
        else:
            upl += u
        price = quotes.get(p.instrument, {}).get("mid", float(p.entry_price))
        opens.append((p.instrument, p.direction, notional_usd(p.instrument, p.units, price), r))
    if broker_summary:  # the broker's numbers are the truth
        upl, missing = float(broker_summary.unrealized), []
        equity = float(broker_summary.nav)
    else:
        equity = balance + upl

    def realised_since(t):
        return float(db.scalar(select(func.coalesce(func.sum(Position.pnl_usd), 0)).where(
            Position.status == "closed", Position.broker == broker, Position.closed_at >= t)) or 0)

    r_day, r_week = realised_since(day_start(now)), realised_since(week_start(now))
    snap_peak = float(db.scalar(select(func.max(EquitySnapshot.equity)).where(EquitySnapshot.broker == broker)) or 0)
    start_bal = float(acct.starting_balance) if broker == "paper" else balance
    peak = max(snap_peak, start_bal, equity)
    state = AccountState(balance, equity, peak, r_day + upl, balance - r_day, r_week + upl, balance - r_week, tuple(opens),
                         round(open_risk, 2))
    info = {"balance": round(balance, 2), "equity": round(equity, 2), "unrealised": round(upl, 2),
            "realised_today": round(r_day, 2), "today_pnl": round(r_day + upl, 2), "week_pnl": round(r_week + upl, 2),
            "peak_equity": round(peak, 2), "drawdown_pct": round((1 - equity / peak) * 100, 2) if peak else 0.0,
            "margin_used": round(float(broker_summary.margin_used), 2) if broker_summary else round(sum(o[2] for o in opens), 2),
            "exposure_notional": round(sum(o[2] for o in opens), 2), "open_risk_usd": round(open_risk, 2), "open_positions": len(open_pos),
            "starting_balance": start_bal, "prices_missing_for": missing,
            "simulated": broker == "paper", "broker": broker,
            "margin_available": float(broker_summary.margin_available) if broker_summary else None}
    return state, info
