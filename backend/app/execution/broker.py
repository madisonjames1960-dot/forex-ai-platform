"""Broker interface and the paper (simulated) broker.

The live broker adapter (Phase 6) implements the same interface. Rules for every broker:
- An order carries a client_order_id. Sending the same id twice returns the first result: no duplicates.
- A position only exists once the broker confirms it (paper: once the row is committed).
"""
from abc import ABC, abstractmethod
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import PaperAccount, Position
from app.market_data.instruments import pip_size
from app.risk.engine import usd


class Broker(ABC):
    simulated: bool

    @abstractmethod
    def open(self, *, client_order_id: str, instrument: str, direction: int, units: int, stop: float,
             target: float | None, quote: dict, meta: dict, now: datetime) -> Position: ...

    @abstractmethod
    def close(self, pos: Position, price: float, reason: str, now: datetime) -> Position: ...

    def move_stop(self, pos: Position, new_stop: float) -> None:
        """Move the stop to LESS risk (the caller checks direction). Records the new stop only once confirmed."""
        raise NotImplementedError

    def close_part(self, pos: Position, units: int, price: float, now: datetime) -> float:
        """Close `units` of an open trade; returns the realised USD result of that part."""
        raise NotImplementedError


class PaperBroker(Broker):
    """Fills at the live ask (buys) or bid (sells) plus slippage. Every fill is labelled simulated."""
    simulated = True
    name = "paper"
    title = "Paper"
    live = False

    def __init__(self, db: Session, slippage_pips: float = 0.5):
        self.db, self.slippage_pips = db, slippage_pips

    def open(self, *, client_order_id, instrument, direction, units, stop, target, quote, meta, now):
        existing = self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        if existing:
            return existing  # idempotent: the same order is never filled twice
        slip = self.slippage_pips * pip_size(instrument)
        price = (quote["ask"] + slip) if direction == 1 else (quote["bid"] - slip)
        spread = quote["ask"] - quote["bid"]
        per_unit = usd(instrument, abs(price - stop), stop)
        from app.risk.guard import OrderBlocked, check_order
        try:  # execution-layer safety check (emergency stop, loss limits, loss room)
            check_order(self.db, instrument, units, units * per_unit)
        except OrderBlocked as e:
            from app.execution.oanda_broker import BrokerRejected
            raise BrokerRejected(f"Blocked before sending: {e}")
        pos = Position(client_order_id=client_order_id, simulated=True, broker=self.name, strategy=meta["strategy"], version=meta["version"],
                       instrument=instrument, direction=direction, units=units, entry_price=price, stop=stop, target=target,
                       risk_usd=round(units * per_unit, 2), max_hours=meta.get("max_hours"), entry_spread=spread,
                       reason=meta.get("reason", ""), status="open", opened_at=now, checked_until=now,
                       cost_usd=round(usd(instrument, (spread / 2 + slip) * units, price), 2))
        self.db.add(pos)
        try:
            self.db.commit()
        except IntegrityError:  # another process filled the same client_order_id first
            self.db.rollback()
            return self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        return pos

    def close(self, pos, price, reason, now):
        if pos.status != "open":
            return pos
        leg = usd(pos.instrument, (price - float(pos.entry_price)) * pos.direction * pos.units, price)
        pnl = leg + float(pos.partial_pnl_usd or 0)  # whole trade, including any part taken off earlier
        pos.status, pos.closed_at, pos.exit_price, pos.exit_reason = "closed", now, price, reason
        pos.pnl_usd = round(pnl, 2)
        pos.r = round(pnl / float(pos.risk_usd), 3) if float(pos.risk_usd) > 0 else 0
        exit_cost = usd(pos.instrument, (float(pos.entry_spread) / 2 + self.slippage_pips * pip_size(pos.instrument)) * pos.units, price)
        pos.cost_usd = round(float(pos.cost_usd) + exit_cost, 2)
        self._credit(leg)
        self.db.commit()
        return pos

    def _credit(self, amount: float) -> None:
        from app.trading.state import paper_account
        acct = paper_account(self.db)
        acct.balance = round(float(acct.balance) + amount, 2)

    def move_stop(self, pos, new_stop):
        pos.stop = new_stop
        self.db.commit()

    def close_part(self, pos, units, price, now):
        units = int(min(units, pos.units - 1))
        if units <= 0:
            return 0.0
        pnl = usd(pos.instrument, (price - float(pos.entry_price)) * pos.direction * units, price)
        cost = usd(pos.instrument, (float(pos.entry_spread) / 2 + self.slippage_pips * pip_size(pos.instrument)) * units, price)
        pos.units -= units
        pos.partial_pnl_usd = round(float(pos.partial_pnl_usd or 0) + pnl, 2)
        pos.cost_usd = round(float(pos.cost_usd) + cost, 2)
        self._credit(pnl)
        self.db.commit()
        return pnl


class SignalBroker(PaperBroker):
    """Signals only: nothing is sent anywhere. Each approved trade becomes a signal the user can place by hand at their
    own broker. The platform follows it at live prices (entry at the live ask/bid, its own stop and target) so results,
    loss limits and strategy checks stay up to date. The paper account is never touched."""
    name = "signals"
    title = "Signals"

    def __init__(self, db: Session):
        super().__init__(db, 0.0)

    def _credit(self, amount: float) -> None:
        pass  # results count against the user's own balance (risk settings), not the paper account

    def close_part(self, pos, units, price, now):
        return 0.0  # a signal is one trade placed by hand: no part closes to copy, only stop moves (sent as alerts)
