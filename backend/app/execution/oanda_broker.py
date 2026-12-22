"""OANDA v20 broker adapter. Practice accounts; live (real money) only when the caller allows it, and new
orders on a live account only while LIVE_TRADING_ENABLED is on and the user has unlocked real money.

Rules:
- Every order carries our client ID (trade clientExtensions.id). Before sending, and after any unclear
  result (timeout, network error, missing fill), we look the trade up at OANDA by that ID (`/trades/@ID`).
  So an order is never sent twice, even after a crash or restart.
- A position is recorded ONLY from OANDA's own fill (orderFillTransaction / the trade OANDA returns).
  Prices, units and P/L come from the broker, never from our request.
- Stop-loss and take-profit are attached to the order, so OANDA holds them even if this app is offline.
- positionFill=OPEN_ONLY: our order can never reduce or close some other position by accident.
- POST requests are never retried blindly; the state is checked first.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Position
from app.execution.broker import Broker, limit_meta
from app.market_data.adapters.oanda import HOSTS, parse_time

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


class BrokerError(Exception):
    """Broker could not be reached or answered unclearly. Safe to show."""


class BrokerRejected(BrokerError):
    """Broker clearly refused the order (nothing was opened)."""


class BrokerUncertain(BrokerError):
    """We cannot tell yet whether the order was filled. Reconciliation will resolve it."""


@dataclass
class AccountSummary:
    currency: str
    balance: float
    nav: float
    unrealized: float
    margin_used: float
    margin_available: float
    open_trades: int


def price_str(instrument: str, price: float) -> str:
    return f"{price:.3f}" if instrument.endswith("JPY") else f"{price:.5f}"


class RealBroker(Broker):
    """A broker that holds real orders (demo or real money). Every adapter follows the same rules as OANDA's:
    our client id on each order, look it up before sending and after any doubt, record only from the broker's
    own fill, stop-loss and take-profit held at the broker. open_trades() returns OANDA-shaped dicts so one
    reconciliation works for all."""
    simulated = False
    live = False
    name = "real"
    title = "Broker"

    def summary(self) -> "AccountSummary": ...

    def open_trades(self) -> list[dict]: ...

    def sync_closed(self, pos: Position) -> Position: ...

    def _check_live(self) -> None:
        if self.live:  # last check before real money moves: server switch on and the user unlocked it
            from app.brokers.service import live_allowed
            if not live_allowed(self.db):
                raise BrokerRejected("Real-money trading is switched off.")

    def _guard(self, instrument: str, units: int, risk_usd: float) -> None:
        """Execution-layer safety check just before an order leaves (emergency stop, loss limits, loss room)."""
        from app.risk.guard import OrderBlocked, check_order
        try:
            check_order(self.db, instrument, units, risk_usd)
        except OrderBlocked as e:
            raise BrokerRejected(f"Blocked before sending: {e}")

    def _record_close(self, pos, price, pnl, reason, when, extra_cost):
        pos.status, pos.closed_at, pos.exit_price, pos.exit_reason = "closed", when, price, reason
        pos.pnl_usd = round(pnl, 2)
        pos.r = round(pnl / float(pos.risk_usd), 3) if float(pos.risk_usd) > 0 else 0
        pos.cost_usd = round(float(pos.cost_usd) + abs(extra_cost), 2)
        self.db.commit()

    @staticmethod
    def close_reason(pos: Position, price: float) -> str:
        stop, target = float(pos.stop), None if pos.target is None else float(pos.target)
        tol = abs(price) * 0.0002
        return ("stop (broker)" if abs(price - stop) <= tol or (price - stop) * pos.direction < 0
                else "target (broker)" if target is not None and abs(price - target) <= tol
                else "closed at broker")


class OandaBroker(RealBroker):
    name = "oanda_practice"
    title = "OANDA"

    def __init__(self, db: Session, token: str, account_id: str, environment: str = "practice",
                 transport: httpx.BaseTransport | None = None, timeout: float = 10.0, allow_live: bool = False):
        if environment not in ("practice", "live") or (environment == "live" and not allow_live):
            raise BrokerError("Only OANDA PRACTICE accounts are allowed here.")
        self.live = environment == "live"
        self.name = "oanda_live" if self.live else "oanda_practice"
        if not token or not account_id:
            raise BrokerError("OANDA is not connected. Add OANDA_API_TOKEN and OANDA_ACCOUNT_ID.")
        self.db, self.account_id = db, account_id
        self._c = httpx.Client(base_url=HOSTS[environment], timeout=timeout, transport=transport,
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                        "Accept-Datetime-Format": "RFC3339"})

    # ---------- low level ----------
    def instrument_specs(self, instruments: list[str]) -> dict:
        from app.market_data.specs import oanda_specs
        return oanda_specs(self._get("/instruments").get("instruments", []), instruments)

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self._c.request(method, f"/v3/accounts/{self.account_id}{path}", **kw)
        except httpx.TimeoutException:
            raise BrokerUncertain("OANDA did not answer in time.")
        except httpx.HTTPError:
            raise BrokerUncertain("Could not reach OANDA.")

    @staticmethod
    def _err(r: httpx.Response) -> str:
        try:
            j = r.json()
        except ValueError:
            return f"HTTP {r.status_code}"
        rej = j.get("orderRejectTransaction") or {}
        return (j.get("errorMessage") or rej.get("rejectReason") or j.get("errorCode") or f"HTTP {r.status_code}")[:300]

    def _get(self, path: str, **kw) -> dict:
        r = self._req("GET", path, **kw)
        if r.status_code == 401:
            raise BrokerError("OANDA rejected the API token.")
        if r.status_code >= 400:
            raise BrokerError(f"OANDA error: {self._err(r)}")
        return r.json()

    # ---------- account ----------
    def summary(self) -> AccountSummary:
        a = self._get("/summary").get("account", {})
        return AccountSummary(a.get("currency", ""), float(a.get("balance", 0)), float(a.get("NAV", 0)),
                              float(a.get("unrealizedPL", 0)), float(a.get("marginUsed", 0)),
                              float(a.get("marginAvailable", 0)), int(a.get("openTradeCount", 0)))

    def open_trades(self) -> list[dict]:
        return self._get("/openTrades").get("trades", [])

    def trade(self, specifier: str) -> dict | None:
        """Trade by OANDA id or by our client id ('@ID'). None if OANDA does not know it."""
        r = self._req("GET", f"/trades/{specifier}")
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise BrokerError(f"OANDA error: {self._err(r)}")
        return r.json().get("trade")

    # ---------- orders ----------
    def _position_from_trade(self, t: dict, client_order_id: str, meta: dict, stop: float, target: float | None,
                             risk_usd: float, quote: dict | None) -> Position:
        units = int(float(t.get("currentUnits") or t.get("initialUnits")))
        spread = (quote["ask"] - quote["bid"]) if quote else 0.0
        pos = Position(client_order_id=client_order_id, simulated=False, broker=self.name, broker_trade_id=str(t["id"]),
                       strategy=meta["strategy"], version=meta["version"], instrument=t["instrument"],
                       direction=1 if units > 0 else -1, units=abs(units), entry_price=float(t["price"]), stop=stop,
                       target=target, risk_usd=round(risk_usd, 2), max_hours=meta.get("max_hours"), entry_spread=spread,
                       reason=meta.get("reason", ""), status="open", opened_at=parse_time(t["openTime"]),
                       checked_until=datetime.now(timezone.utc), cost_usd=0)
        self.db.add(pos)
        self.db.commit()
        return pos

    def open(self, *, client_order_id, instrument, direction, units, stop, target, quote, meta, now):
        self._check_live()
        if not ID_RE.match(client_order_id):
            raise BrokerRejected("Invalid client order id.")
        local = self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        if local:
            return local  # already recorded: never send again
        per_unit = abs((quote["ask"] if direction == 1 else quote["bid"]) - stop)
        from app.risk.engine import usd
        risk_usd = units * usd(instrument, per_unit, stop)
        existing = self.trade(f"@{client_order_id}")  # sent before a crash/timeout? adopt it, do not resend
        if existing:
            return self._position_from_trade(existing, client_order_id, meta, stop, target, risk_usd, quote)
        self._guard(instrument, units, risk_usd)

        order = {"type": "MARKET", "instrument": instrument, "units": str(units * direction), "timeInForce": "FOK",
                 "positionFill": "OPEN_ONLY",
                 "stopLossOnFill": {"price": price_str(instrument, stop), "timeInForce": "GTC"},
                 "clientExtensions": {"id": f"o-{client_order_id}", "tag": "fxai"},
                 "tradeClientExtensions": {"id": client_order_id, "tag": "fxai",
                                           "comment": f"{meta['strategy']} v{meta['version']}"[:120]}}
        if target is not None:
            order["takeProfitOnFill"] = {"price": price_str(instrument, target), "timeInForce": "GTC"}
        try:
            r = self._req("POST", "/orders", json={"order": order})
        except BrokerUncertain:
            t = self._lookup_after_doubt(client_order_id)
            if t:
                return self._position_from_trade(t, client_order_id, meta, stop, target, risk_usd, quote)
            raise BrokerUncertain("Order result unknown (no answer and no trade found yet). Reconciliation will check again.")
        if r.status_code in (400, 404):
            raise BrokerRejected(f"OANDA rejected the order: {self._err(r)}")
        if r.status_code == 401:
            raise BrokerRejected("OANDA rejected the API token.")
        if r.status_code >= 500:
            t = self._lookup_after_doubt(client_order_id)
            if t:
                return self._position_from_trade(t, client_order_id, meta, stop, target, risk_usd, quote)
            raise BrokerUncertain(f"OANDA server error {r.status_code}; no trade found. Reconciliation will check again.")
        body = r.json()
        if body.get("orderCancelTransaction") and not body.get("orderFillTransaction"):
            raise BrokerRejected(f"OANDA cancelled the order: {body['orderCancelTransaction'].get('reason', 'unknown reason')}")
        fill = body.get("orderFillTransaction") or {}
        opened = fill.get("tradeOpened") or {}
        if not opened.get("tradeID"):
            t = self._lookup_after_doubt(client_order_id)
            if t:
                return self._position_from_trade(t, client_order_id, meta, stop, target, risk_usd, quote)
            raise BrokerUncertain("OANDA answered without opening a trade; nothing recorded.")
        # Confirm against the broker's own record of the trade.
        t = self.trade(str(opened["tradeID"])) or {"id": opened["tradeID"], "instrument": instrument,
                                                    "price": opened.get("price") or fill.get("price"),
                                                    "currentUnits": opened.get("units"), "openTime": fill.get("time")}
        pos = self._position_from_trade(t, client_order_id, meta, stop, target, risk_usd, quote)
        hs = fill.get("halfSpreadCost")
        if hs is not None:
            pos.cost_usd = round(abs(float(hs)), 2)
            self.db.commit()
        return pos

    # ---------- limit orders ----------
    def place_limit(self, po) -> None:
        self._check_live()
        coid = po.client_order_id
        if not ID_RE.match(coid):
            raise BrokerRejected("Invalid client order id.")
        units, stop = int(float(po.units)), float(po.stop)
        self._guard(po.instrument, units, float(po.risk_usd))
        order = {"type": "LIMIT", "instrument": po.instrument, "units": str(units * int(po.direction)),
                 "price": price_str(po.instrument, float(po.entry)), "timeInForce": "GTD",
                 "gtdTime": po.expires_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z"),
                 "positionFill": "OPEN_ONLY", "triggerCondition": "DEFAULT",
                 "stopLossOnFill": {"price": price_str(po.instrument, stop), "timeInForce": "GTC"},
                 "clientExtensions": {"id": f"o-{coid}", "tag": "fxai"},
                 "tradeClientExtensions": {"id": coid, "tag": "fxai", "comment": f"{po.strategy} v{po.version}"[:120]}}
        if po.target is not None:
            order["takeProfitOnFill"] = {"price": price_str(po.instrument, float(po.target)), "timeInForce": "GTC"}
        try:
            r = self._req("POST", "/orders", json={"order": order})
        except BrokerUncertain:
            if self._order(coid):  # it did arrive
                po.broker_order_id = f"@o-{coid}"
                self.db.commit()
                return
            raise
        if r.status_code in (400, 404):
            raise BrokerRejected(f"OANDA rejected the limit order: {self._err(r)}")
        if r.status_code >= 400:
            raise BrokerUncertain(f"OANDA error {r.status_code} on the limit order.")
        body = r.json()
        if body.get("orderCancelTransaction") and not body.get("orderFillTransaction"):
            raise BrokerRejected(f"OANDA cancelled the limit order: {body['orderCancelTransaction'].get('reason', 'unknown reason')}")
        tx = body.get("orderCreateTransaction") or {}
        po.broker_order_id = str(tx.get("id") or f"@o-{coid}")
        self.db.commit()

    def _order(self, coid: str) -> dict | None:
        r = self._req("GET", f"/orders/@o-{coid}")
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise BrokerError(f"OANDA error: {self._err(r)}")
        return r.json().get("order")

    def limit_state(self, po, now, bars=None, quote=None) -> str:
        local = self.db.scalar(select(Position).where(Position.client_order_id == po.client_order_id))
        if local is not None:  # already recorded (e.g. adopted by reconciliation)
            po.position_id = local.id
            return "filled"
        t = self.trade(f"@{po.client_order_id}")
        if t:
            from app.risk.engine import usd
            units = abs(int(float(t.get("initialUnits") or t.get("currentUnits"))))
            risk = units * usd(po.instrument, abs(float(t["price"]) - float(po.stop)), float(po.stop))
            pos = self._position_from_trade(t, po.client_order_id, limit_meta(po), float(po.stop),
                                            None if po.target is None else float(po.target), risk, None)
            po.position_id = pos.id
            self.db.commit()
            return "filled"
        o = self._order(po.client_order_id)
        return "pending" if o and o.get("state") == "PENDING" else "gone"

    def cancel_limit(self, po) -> None:
        r = self._req("PUT", f"/orders/@o-{po.client_order_id}/cancel")
        if r.status_code in (200, 201, 404):
            return
        raise BrokerError(f"OANDA could not cancel the limit order: {self._err(r)}")

    def _lookup_after_doubt(self, client_order_id: str) -> dict | None:
        try:
            return self.trade(f"@{client_order_id}")
        except BrokerError:
            return None

    def close(self, pos: Position, price: float | None, reason: str, now: datetime) -> Position:
        """Close at OANDA; record OANDA's fill price and realised P/L. `price` is ignored (broker decides)."""
        if pos.status != "open":
            return pos
        r = self._req("PUT", f"/trades/{pos.broker_trade_id}/close", json={"units": "ALL"})
        if r.status_code == 404 or (r.status_code == 400 and "TRADE_DOESNT_EXIST" in r.text):
            return self.sync_closed(pos)  # already closed at OANDA (stop/target hit)
        if r.status_code >= 400:
            raise BrokerError(f"OANDA could not close the trade: {self._err(r)}")
        fill = r.json().get("orderFillTransaction")
        if not fill:
            raise BrokerError("OANDA did not confirm the close. It will be checked again next cycle.")
        closed = fill.get("tradesClosed") or []
        pnl = sum(float(c.get("realizedPL", 0)) + float(c.get("financing", 0)) for c in closed) if closed else float(fill.get("pl", 0))
        pnl += float(pos.partial_pnl_usd or 0)  # parts taken off earlier belong to the same trade
        self._record_close(pos, float(fill["price"]), pnl, reason, parse_time(fill["time"]) if fill.get("time") else now,
                           float(fill.get("halfSpreadCost") or 0))
        return pos

    def move_stop(self, pos: Position, new_stop: float) -> None:
        r = self._req("PUT", f"/trades/{pos.broker_trade_id}/orders",
                      json={"stopLoss": {"price": price_str(pos.instrument, new_stop), "timeInForce": "GTC"}})
        if r.status_code >= 400:
            raise BrokerError(f"OANDA did not move the stop: {self._err(r)}")
        if not r.json().get("stopLossOrderTransaction"):
            raise BrokerError("OANDA did not confirm the new stop.")
        pos.stop = float(price_str(pos.instrument, new_stop))
        self.db.commit()

    def close_part(self, pos: Position, units: int, price: float | None, now: datetime) -> float:
        units = int(min(units, pos.units - 1))
        if units <= 0:
            return 0.0
        r = self._req("PUT", f"/trades/{pos.broker_trade_id}/close", json={"units": str(units)})
        if r.status_code >= 400:
            raise BrokerError(f"OANDA did not close part of the trade: {self._err(r)}")
        fill = r.json().get("orderFillTransaction") or {}
        red = fill.get("tradeReduced")
        if not red:
            raise BrokerError("OANDA did not confirm the partial close.")
        pnl = float(red.get("realizedPL", 0)) + float(red.get("financing", 0))
        pos.units -= abs(int(float(red.get("units", units))))
        pos.partial_pnl_usd = round(float(pos.partial_pnl_usd or 0) + pnl, 2)
        pos.cost_usd = round(float(pos.cost_usd) + abs(float(fill.get("halfSpreadCost") or 0)), 2)
        self.db.commit()
        return pnl

    def sync_closed(self, pos: Position) -> Position:
        """Record a trade OANDA already closed (stop-loss, take-profit or closed elsewhere)."""
        t = self.trade(str(pos.broker_trade_id))
        if t is None or t.get("state") != "CLOSED":
            raise BrokerError(f"Trade {pos.broker_trade_id} is not open at OANDA but not reported closed either.")
        price = float(t.get("averageClosePrice") or 0)
        reason = self.close_reason(pos, price)
        pnl = float(t.get("realizedPL", 0)) + float(t.get("financing", 0))
        self._record_close(pos, price, pnl, reason, parse_time(t["closeTime"]) if t.get("closeTime") else datetime.now(timezone.utc), 0.0)
        return pos
