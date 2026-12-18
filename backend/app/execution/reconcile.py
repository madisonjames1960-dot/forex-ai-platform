"""Reconciliation: the broker is the source of truth for what is open.

Each cycle (and therefore after every restart) we compare the broker's open trades with our records
(every adapter returns them in OANDA's shape):
- ours and open at OANDA -> check units match
- ours but gone at OANDA -> OANDA closed it (stop/target): record OANDA's close price and P/L
- at OANDA with our client id but not in our records (e.g. crash right after sending) -> adopt it
- at OANDA without our id (opened elsewhere) -> unexplained: new trades are switched off and the owner alerted
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.db.models import Position
from app.execution.oanda_broker import BrokerError, RealBroker
from app.market_data.adapters.oanda import parse_time
from app.trading import state as st


def reconcile(db: Session, broker: RealBroker) -> dict:
    trades = broker.open_trades()
    by_id = {str(t["id"]): t for t in trades}
    issues, adopted, closed = [], 0, 0
    local = db.scalars(select(Position).where(Position.status == "open", Position.broker == broker.name)).all()
    known_ids = set()
    for p in local:
        known_ids.add(str(p.broker_trade_id))
        t = by_id.get(str(p.broker_trade_id))
        if t is None:
            try:
                broker.sync_closed(p)
                closed += 1
            except BrokerError as e:
                issues.append(f"{p.instrument} trade {p.broker_trade_id}: {e}")
            continue
        units = abs(int(float(t.get("currentUnits", 0))))
        if units != p.units:
            issues.append(f"{p.instrument} trade {p.broker_trade_id}: {broker.title} has {units} units, platform has {p.units}.")

    for tid, t in by_id.items():
        if tid in known_ids:
            continue
        cid = (t.get("clientExtensions") or {}).get("id", "")
        if cid.startswith("fxai-"):
            if db.scalar(select(Position).where(Position.client_order_id == cid)):
                issues.append(f"Trade {tid} ({cid}) is open at {broker.title} but closed in the platform.")
                continue
            sl = (t.get("stopLossOrder") or {}).get("price")
            tp = (t.get("takeProfitOrder") or {}).get("price")
            comment = (t.get("clientExtensions") or {}).get("comment", "")
            strategy, _, version = comment.partition(" v")
            units = int(float(t.get("currentUnits", 0)))
            db.add(Position(client_order_id=cid, simulated=False, broker=broker.name, broker_trade_id=tid,
                            strategy=strategy or "unknown", version=version or "?", instrument=t["instrument"],
                            direction=1 if units > 0 else -1, units=abs(units), entry_price=float(t["price"]),
                            stop=float(sl) if sl else 0, target=float(tp) if tp else None, risk_usd=0, entry_spread=0,
                            reason="Adopted by reconciliation (order confirmed after a timeout or restart).",
                            status="open", opened_at=parse_time(t["openTime"]), checked_until=parse_time(t["openTime"])))
            db.commit()
            adopted += 1
            if not sl:
                issues.append(f"Adopted trade {tid} on {t['instrument']} has no stop-loss at {broker.title}.")
        else:
            issues.append(f"Unknown trade {tid} on {t.get('instrument')} ({t.get('currentUnits')} units) was opened outside the platform.")

    s = st.system_state(db)
    if issues:
        if (s.reconcile_issues or []) != issues:
            audit(db, "system", "reconcile.mismatch", issues=issues)
        s.new_trades_enabled = False  # unexplained state: stop new trades until the owner checks
    s.reconcile_issues = issues
    db.commit()
    return {"ok": not issues, "issues": issues, "adopted": adopted, "closed": closed, "broker_open": len(trades)}
