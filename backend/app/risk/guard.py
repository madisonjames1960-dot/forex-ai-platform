"""Last check at the execution layer, run inside every broker's open() just before an order is sent.

The risk engine already checked the trade. This is a second, independent check, so that no code path
(a bug, a new feature, an AI explanation, a chat command) can get an order out while:
- the emergency stop is on,
- the daily or weekly loss limit or the drawdown limit is already reached, or
- this order's risk would not fit in the loss room left after the open trades' risk.
Deterministic, no AI. Raises OrderBlocked, which brokers report as a rejected order (nothing is sent).
"""
from datetime import datetime, timezone

from sqlalchemy.orm import Session


class OrderBlocked(Exception):
    pass


def check_order(db: Session, instrument: str, units: int, risk_usd: float, quotes: dict | None = None,
                now: datetime | None = None) -> None:
    from app.trading import state as st
    now = now or datetime.now(timezone.utc)
    sysrow = st.system_state(db)
    if sysrow.emergency_stop:
        raise OrderBlocked("Emergency stop is ON, so no orders are sent.")
    if units < 1:
        raise OrderBlocked("Order size is zero.")
    if quotes is None:
        from app.trading.cycle import _quotes
        quotes = _quotes(db)[0]
    acct, _ = st.account_state(db, quotes, now)
    lim = st.limits(st.risk_settings(db))
    day_limit = acct.day_start_equity * lim.max_daily_loss_pct / 100
    week_limit = acct.week_start_equity * lim.max_weekly_loss_pct / 100
    if acct.day_pnl <= -day_limit:
        raise OrderBlocked(f"Daily loss limit reached ({acct.day_pnl:+.2f} USD, limit -{day_limit:.2f}).")
    if acct.week_pnl <= -week_limit:
        raise OrderBlocked(f"Weekly loss limit reached ({acct.week_pnl:+.2f} USD, limit -{week_limit:.2f}).")
    dd = (1 - acct.equity / acct.peak_equity) * 100 if acct.peak_equity > 0 else 0
    if dd >= lim.max_drawdown_pct:
        raise OrderBlocked(f"Drawdown limit reached ({dd:.2f}%, limit {lim.max_drawdown_pct}%).")
    day_room = day_limit + acct.day_pnl - acct.open_risk_usd
    week_room = week_limit + acct.week_pnl - acct.open_risk_usd
    if risk_usd > min(day_room, week_room) + 0.01:
        raise OrderBlocked(f"Not enough loss room left for this order: it risks ${risk_usd:.2f}, room left "
                           f"${max(min(day_room, week_room), 0):.2f} after open trades.")


def limit_breach(db: Session, quotes: dict, now: datetime, summary=None) -> str | None:
    """Which loss limit is already past (realised + open losses), or None. Used to close everything."""
    from app.trading import state as st
    acct, _ = st.account_state(db, quotes, now, summary)
    lim = st.limits(st.risk_settings(db))
    day_limit = acct.day_start_equity * lim.max_daily_loss_pct / 100
    week_limit = acct.week_start_equity * lim.max_weekly_loss_pct / 100
    if acct.day_pnl <= -day_limit:
        return f"Daily loss limit passed: today {acct.day_pnl:+.2f} USD (limit -{day_limit:.2f})"
    if acct.week_pnl <= -week_limit:
        return f"Weekly loss limit passed: this week {acct.week_pnl:+.2f} USD (limit -{week_limit:.2f})"
    dd = (1 - acct.equity / acct.peak_equity) * 100 if acct.peak_equity > 0 else 0
    if dd >= lim.max_drawdown_pct:
        return f"Drawdown limit passed: {dd:.2f}% (limit {lim.max_drawdown_pct}%)"
    return None
