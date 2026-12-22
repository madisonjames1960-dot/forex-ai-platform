"""MetaTrader 4/5 accounts through MetaApi (metaapi.cloud). Same rules as the OANDA adapter:
- Every order carries our client id (MetaApi `clientId`). Before sending, and after any unclear result,
  we look for an open position with that id, so an order is never sent twice.
- A position is recorded only from MetaApi's own position record (fill price, volume, stop, target).
- Stop-loss and take-profit go with the order, so the broker holds them even if this app is offline.
- Volume is rounded DOWN to the broker's lot step, so the real risk is never more than the risk engine allowed.
The platform owner's MetaApi token (METAAPI_TOKEN) is used; each user's MetaApi account id is stored per user.
"""
import hashlib
import re
import secrets
import time
from datetime import datetime, timezone
from math import floor

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Position
from app.execution.broker import limit_meta
from app.execution.oanda_broker import (ID_RE, AccountSummary, BrokerError, BrokerRejected, BrokerUncertain,
                                        RealBroker)
from app.market_data.adapters.oanda import parse_time
from app.market_data.base import Bar, Quote
from app.market_data.instruments import CATALOGUE, MAJORS, TIMEFRAMES

PROVISIONING = "https://mt-provisioning-api-v1.agiliumtrade.agiliumtrade.ai"
REGION_RE = re.compile(r"^[a-z0-9-]{2,40}$")
DONE_CODES = {"TRADE_RETCODE_DONE", "TRADE_RETCODE_PLACED", "TRADE_RETCODE_DONE_PARTIAL"}


def client_host(region: str) -> str:
    if not REGION_RE.match(region or ""):
        raise BrokerError("Unknown MetaApi region.")
    return f"https://mt-client-api-v1.{region}.agiliumtrade.ai"


def market_data_host(region: str) -> str:
    if not REGION_RE.match(region or ""):
        raise BrokerError("Unknown MetaApi region.")
    return f"https://mt-market-data-client-api-v1.{region}.agiliumtrade.ai"


TIMEFRAME_NAMES = {"M1": "1m", "M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D": "1d", "W": "1w"}


def _err(r: httpx.Response) -> str:
    try:
        j = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    return str(j.get("message") or j.get("error") or f"HTTP {r.status_code}")[:300]


class MetaApiProvisioning:
    """Creates and removes MetaTrader accounts in the owner's MetaApi account."""

    def __init__(self, token: str, transport: httpx.BaseTransport | None = None, timeout: float = 30.0):
        if not token:
            raise BrokerError("MetaTrader accounts aren't set up on this platform (no METAAPI_TOKEN).")
        self._c = httpx.Client(base_url=PROVISIONING, timeout=timeout, transport=transport,
                               headers={"auth-token": token, "Content-Type": "application/json"})

    def create(self, *, login: str, password: str, server: str, platform: str, name: str, key: str = "",
               sleep=None) -> dict:
        # reliability "regular" = one server instead of two, which keeps the monthly cost down
        body = {"login": login, "password": password, "server": server, "platform": platform, "name": name[:60],
                "magic": 0, "manualTrades": False, "type": "cloud-g2", "reliability": "regular"}
        # The same id for the same user, login and server, even when the user presses Connect again, so MetaApi
        # never creates (and bills) the account twice.
        # (within the same hour, so the same login can be added again later after being removed)
        hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
        tid = (hashlib.sha256(f"fxai|{key}|{platform}|{login}|{server}|{hour}".encode()).hexdigest()[:32]
               if key else secrets.token_hex(16))
        wait = sleep or time.sleep
        waited = 0.0
        while True:
            try:
                r = self._c.post("/users/current/accounts", json=body, headers={"transaction-id": tid})
            except httpx.HTTPError:
                raise BrokerError("Could not reach MetaApi. Try again.")
            if r.status_code == 202:  # MetaApi is still finding the broker's settings: ask again when it says
                try:
                    after = min(max(float(r.headers.get("retry-after") or 5), 1.0), 10.0)
                except ValueError:
                    after = 5.0
                if waited + after > 40:
                    break
                wait(after)
                waited += after
                continue
            if r.status_code in (200, 201):
                return r.json()
            if r.status_code == 401:
                raise BrokerError("MetaApi rejected the platform's MetaApi token.")
            j = {}
            try:
                j = r.json()
            except ValueError:
                pass
            code = str(j.get("error") or j.get("id") or "")
            details = str(j.get("details") or "")
            if "E_SRV_NOT_FOUND" in code + details:
                raise BrokerRejected("MetaApi couldn't find that server name. Copy it exactly as MetaTrader shows it.")
            if "E_AUTH" in code + details:
                raise BrokerRejected("The broker refused that login or password.")
            raise BrokerRejected(f"MetaApi refused the account: {_err(r)}")
        raise BrokerError("MetaApi is still finding your broker's settings. Press Connect again in a minute "
                          "(it won't create the account twice).")

    def get(self, account_id: str) -> dict:
        try:
            r = self._c.get(f"/users/current/accounts/{account_id}")
        except httpx.HTTPError:
            raise BrokerError("Could not reach MetaApi.")
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi error: {_err(r)}")
        return r.json()

    def remove(self, account_id: str) -> None:
        try:
            r = self._c.delete(f"/users/current/accounts/{account_id}")
        except httpx.HTTPError:
            raise BrokerError("Could not reach MetaApi to remove the account. Try again.")
        if r.status_code not in (200, 202, 204, 404):
            raise BrokerError(f"MetaApi could not remove the account: {_err(r)}")


class MetaApiBroker(RealBroker):
    title = "MetaTrader"

    def __init__(self, db: Session, token: str, account_id: str, region: str, environment: str = "practice",
                 suffix: str = "", transport: httpx.BaseTransport | None = None, timeout: float = 20.0,
                 allow_live: bool = False):
        if environment not in ("practice", "live") or (environment == "live" and not allow_live):
            raise BrokerError("Only demo accounts are allowed here.")
        if not token:
            raise BrokerError("MetaTrader accounts aren't set up on this platform (no METAAPI_TOKEN).")
        self.live = environment == "live"
        self.name = "metaapi_live" if self.live else "metaapi_practice"
        self.db, self.account_id, self.suffix = db, account_id, suffix or ""
        self.region, self._transport = region, transport
        self._c = httpx.Client(base_url=client_host(region), timeout=timeout, transport=transport,
                               headers={"auth-token": token, "Content-Type": "application/json"})
        self._spec: dict[str, dict] = {}

    # ---------- low level ----------
    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self._c.request(method, f"/users/current/accounts/{self.account_id}{path}", **kw)
        except httpx.TimeoutException:
            raise BrokerUncertain("MetaApi did not answer in time.")
        except httpx.HTTPError:
            raise BrokerUncertain("Could not reach MetaApi.")

    def _get(self, path: str, **kw):
        r = self._req("GET", path, **kw)
        if r.status_code == 401:
            raise BrokerError("MetaApi rejected the platform's token.")
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi error: {_err(r)}")
        return r.json()

    def symbol(self, instrument: str) -> str:
        return instrument.replace("_", "") + self.suffix

    def instrument(self, symbol: str) -> str | None:
        s = symbol[: len(symbol) - len(self.suffix)] if self.suffix and symbol.endswith(self.suffix) else symbol
        inst = f"{s[:3]}_{s[3:6]}" if len(s) == 6 else s
        return inst if inst in CATALOGUE else None

    def spec(self, instrument: str) -> dict:
        if instrument not in self._spec:
            self._spec[instrument] = self._get(f"/symbols/{self.symbol(instrument)}/specification")
        return self._spec[instrument]

    def instrument_specs(self, instruments: list[str]) -> dict:
        """Real contract details from the MetaTrader server (via MetaApi). MT volumes are in lots."""
        out = {}
        for inst in instruments:
            try:
                sp = self.spec(inst)
            except BrokerError:
                out[inst] = {"available": False}
                continue
            c = float(sp.get("contractSize") or 100000)
            mode = str(sp.get("tradeMode") or "SYMBOL_TRADE_MODE_FULL")
            out[inst] = {"available": mode.endswith("FULL"), "broker_symbol": self.symbol(inst), "contract_size": c,
                         "min_units": float(sp.get("minVolume") or 0.01) * c, "unit_step": float(sp.get("volumeStep") or 0.01) * c,
                         "max_units": float(sp["maxVolume"]) * c if sp.get("maxVolume") else None,
                         "digits": sp.get("digits"), "tick_size": sp.get("tickSize"), "swap_long": sp.get("swapLong"),
                         "swap_short": sp.get("swapShort"), "trade_mode": mode, "source": "MetaTrader"}
        return out

    def _contract(self, instrument: str) -> float:
        return float(self.spec(instrument).get("contractSize") or 100000)

    # ---------- account ----------
    def summary(self) -> AccountSummary:
        a = self._get("/account-information")
        positions = self._get("/positions")
        upl = sum(float(p.get("unrealizedProfit", p.get("profit", 0)) or 0) for p in positions)
        balance, equity = float(a.get("balance", 0)), float(a.get("equity", 0))
        return AccountSummary(a.get("currency", ""), balance, equity, equity - balance if equity else upl,
                              float(a.get("margin", 0)), float(a.get("freeMargin", 0)), len(positions))

    def _as_trade(self, p: dict) -> dict:
        inst = self.instrument(p.get("symbol", "")) or p.get("symbol", "")
        units = float(p.get("volume", 0)) * (self._contract(inst) if inst in CATALOGUE else 100000)
        sign = 1 if p.get("type") == "POSITION_TYPE_BUY" else -1
        return {"id": str(p["id"]), "instrument": inst, "currentUnits": str(int(round(units)) * sign),
                "price": p.get("openPrice"), "openTime": p.get("time"),
                "clientExtensions": {"id": p.get("clientId") or "", "comment": p.get("comment") or ""},
                "stopLossOrder": {"price": p["stopLoss"]} if p.get("stopLoss") else None,
                "takeProfitOrder": {"price": p["takeProfit"]} if p.get("takeProfit") else None}

    def open_trades(self) -> list[dict]:
        return [self._as_trade(p) for p in self._get("/positions")]

    def _find_by_client_id(self, client_order_id: str) -> dict | None:
        for p in self._get("/positions"):
            if p.get("clientId") == client_order_id:
                return p
        return None

    # ---------- orders ----------
    def _record_open(self, p: dict, client_order_id: str, meta: dict, instrument: str, risk_usd: float,
                     quote: dict | None, plan_stop: float, plan_target: float | None) -> Position:
        units = int(round(float(p["volume"]) * self._contract(instrument)))
        pos = Position(client_order_id=client_order_id, simulated=False, broker=self.name, broker_trade_id=str(p["id"]),
                       strategy=meta["strategy"], version=meta["version"], instrument=instrument,
                       direction=1 if p.get("type") == "POSITION_TYPE_BUY" else -1, units=units,
                       entry_price=float(p["openPrice"]), stop=float(p.get("stopLoss") or plan_stop),
                       target=float(p["takeProfit"]) if p.get("takeProfit") else plan_target,
                       risk_usd=round(risk_usd, 2), max_hours=meta.get("max_hours"),
                       entry_spread=(quote["ask"] - quote["bid"]) if quote else 0.0, reason=meta.get("reason", ""),
                       status="open", opened_at=parse_time(p["time"]) if p.get("time") else datetime.now(timezone.utc),
                       checked_until=datetime.now(timezone.utc),
                       cost_usd=round(abs(float(p.get("commission") or 0)), 2))
        self.db.add(pos)
        self.db.commit()
        return pos

    def lots_for(self, instrument: str, units: int) -> float:
        """Units -> lots, rounded DOWN to the broker's step. 0 if below the broker's minimum."""
        sp = self.spec(instrument)
        step = float(sp.get("volumeStep") or 0.01)
        lots = floor(units / self._contract(instrument) / step + 1e-9) * step
        lots = min(lots, float(sp.get("maxVolume") or lots))
        return round(lots, 8) if lots >= float(sp.get("minVolume") or step) - 1e-12 else 0.0

    def open(self, *, client_order_id, instrument, direction, units, stop, target, quote, meta, now):
        self._check_live()
        if not ID_RE.match(client_order_id) or len(client_order_id) > 26:
            raise BrokerRejected("Invalid client order id.")
        local = self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        if local:
            return local
        from app.risk.engine import usd
        existing = self._find_by_client_id(client_order_id)
        per_unit = abs((quote["ask"] if direction == 1 else quote["bid"]) - stop)
        if existing:
            sent = int(round(float(existing["volume"]) * self._contract(instrument)))
            return self._record_open(existing, client_order_id, meta, instrument, sent * usd(instrument, per_unit, stop),
                                     quote, stop, target)
        lots = self.lots_for(instrument, units)
        if lots <= 0:
            raise BrokerRejected(f"{units} units is below this broker's smallest trade size, so no order was sent. "
                                 "A bigger account or a higher risk per trade is needed for this broker.")
        sent_units = int(round(lots * self._contract(instrument)))
        risk_usd = sent_units * usd(instrument, per_unit, stop)
        self._guard(instrument, sent_units, risk_usd)
        digits = int(self.spec(instrument).get("digits") or (3 if instrument.endswith("JPY") else 5))
        body = {"actionType": "ORDER_TYPE_BUY" if direction == 1 else "ORDER_TYPE_SELL",
                "symbol": self.symbol(instrument), "volume": lots, "stopLoss": round(stop, digits),
                "clientId": client_order_id}
        if target is not None:
            body["takeProfit"] = round(target, digits)
        try:
            r = self._req("POST", "/trade", json=body)
        except BrokerUncertain:
            return self._after_doubt(client_order_id, meta, instrument, risk_usd, quote, stop, target,
                                     "Order result unknown (no answer from MetaApi).")
        if r.status_code == 401:
            raise BrokerRejected("MetaApi rejected the platform's token.")
        if r.status_code >= 500:
            return self._after_doubt(client_order_id, meta, instrument, risk_usd, quote, stop, target,
                                     f"MetaApi server error {r.status_code}.")
        if r.status_code >= 400:
            raise BrokerRejected(f"MetaApi rejected the order: {_err(r)}")
        j = r.json()
        if j.get("stringCode") not in DONE_CODES:
            raise BrokerRejected(f"The broker rejected the order: {j.get('message') or j.get('stringCode') or 'unknown reason'}")
        p = None
        if j.get("positionId"):
            r2 = self._req("GET", f"/positions/{j['positionId']}")
            p = r2.json() if r2.status_code == 200 else None
        p = p or self._find_by_client_id(client_order_id)
        if not p:
            raise BrokerUncertain("The broker accepted the order but the position isn't visible yet. Reconciliation will check again.")
        return self._record_open(p, client_order_id, meta, instrument, risk_usd, quote, stop, target)

    def _after_doubt(self, client_order_id, meta, instrument, risk_usd, quote, stop, target, why):
        try:
            p = self._find_by_client_id(client_order_id)
        except BrokerError:
            p = None
        if p:
            return self._record_open(p, client_order_id, meta, instrument, risk_usd, quote, stop, target)
        raise BrokerUncertain(f"{why} No position found yet. Reconciliation will check again.")

    # ---------- limit orders ----------
    def _find_order(self, po) -> dict | None:
        for o in self._get("/orders"):
            if o.get("clientId") == po.client_order_id or (po.broker_order_id and str(o.get("id")) == str(po.broker_order_id)):
                return o
        return None

    def place_limit(self, po) -> None:
        self._check_live()
        coid = po.client_order_id
        if not ID_RE.match(coid) or len(coid) > 26:
            raise BrokerRejected("Invalid client order id.")
        lots = self.lots_for(po.instrument, int(float(po.units)))
        if lots <= 0:
            raise BrokerRejected(f"{int(float(po.units))} units is below this broker's smallest trade size.")
        self._guard(po.instrument, int(float(po.units)), float(po.risk_usd))
        digits = int(self.spec(po.instrument).get("digits") or (3 if po.instrument.endswith("JPY") else 5))
        body = {"actionType": "ORDER_TYPE_BUY_LIMIT" if int(po.direction) == 1 else "ORDER_TYPE_SELL_LIMIT",
                "symbol": self.symbol(po.instrument), "volume": lots, "openPrice": round(float(po.entry), digits),
                "stopLoss": round(float(po.stop), digits), "clientId": coid,
                "expiration": {"type": "ORDER_TIME_SPECIFIED",
                               "time": po.expires_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}}
        if po.target is not None:
            body["takeProfit"] = round(float(po.target), digits)
        try:
            r = self._req("POST", "/trade", json=body)
        except BrokerUncertain:
            o = self._find_order(po)
            if o:
                po.broker_order_id = str(o.get("id"))
                self.db.commit()
                return
            raise
        if r.status_code >= 500:
            raise BrokerUncertain(f"MetaApi server error {r.status_code} on the limit order.")
        if r.status_code >= 400:
            raise BrokerRejected(f"MetaApi rejected the limit order: {_err(r)}")
        j = r.json()
        if j.get("stringCode") not in DONE_CODES:
            raise BrokerRejected(f"The broker rejected the limit order: {j.get('message') or j.get('stringCode') or 'unknown reason'}")
        po.broker_order_id = str(j.get("orderId") or "") or None
        self.db.commit()

    def limit_state(self, po, now, bars=None, quote=None) -> str:
        local = self.db.scalar(select(Position).where(Position.client_order_id == po.client_order_id))
        if local is not None:
            po.position_id = local.id
            return "filled"
        p = self._find_by_client_id(po.client_order_id)
        if p:
            from app.risk.engine import usd
            units = float(p["volume"]) * self._contract(po.instrument)
            risk = units * usd(po.instrument, abs(float(p["openPrice"]) - float(po.stop)), float(po.stop))
            pos = self._record_open(p, po.client_order_id, limit_meta(po), po.instrument, risk, None, float(po.stop),
                                    None if po.target is None else float(po.target))
            po.position_id = pos.id
            self.db.commit()
            return "filled"
        return "pending" if self._find_order(po) else "gone"

    def cancel_limit(self, po) -> None:
        oid = po.broker_order_id or (self._find_order(po) or {}).get("id")
        if not oid:
            return
        r = self._req("POST", "/trade", json={"actionType": "ORDER_CANCEL", "orderId": str(oid)})
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi could not cancel the limit order: {_err(r)}")
        j = r.json()
        if j.get("stringCode") not in DONE_CODES and self._find_order(po):
            raise BrokerError(f"The broker did not cancel the limit order: {j.get('message') or j.get('stringCode')}")

    def close(self, pos: Position, price: float | None, reason: str, now: datetime) -> Position:
        if pos.status != "open":
            return pos
        r = self._req("POST", "/trade", json={"actionType": "POSITION_CLOSE_ID", "positionId": str(pos.broker_trade_id)})
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi could not close the trade: {_err(r)}")
        j = r.json()
        if j.get("stringCode") not in DONE_CODES:
            if "POSITION_CLOSED" in str(j.get("stringCode")) or "INVALID" in str(j.get("stringCode")):
                return self.sync_closed(pos)  # already closed at the broker (stop/target hit)
            raise BrokerError(f"The broker did not close the trade: {j.get('message') or j.get('stringCode')}")
        return self.sync_closed(pos, reason)

    def _trade_action(self, body: dict, what: str) -> dict:
        r = self._req("POST", "/trade", json=body)
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi could not {what}: {_err(r)}")
        j = r.json()
        if j.get("stringCode") not in DONE_CODES:
            raise BrokerError(f"The broker did not {what}: {j.get('message') or j.get('stringCode')}")
        return j

    def move_stop(self, pos: Position, new_stop: float) -> None:
        digits = int(self.spec(pos.instrument).get("digits") or (3 if pos.instrument.endswith("JPY") else 5))
        body = {"actionType": "POSITION_MODIFY", "positionId": str(pos.broker_trade_id), "stopLoss": round(new_stop, digits)}
        if pos.target is not None:
            body["takeProfit"] = round(float(pos.target), digits)  # keep the target (MT5 replaces both)
        self._trade_action(body, "move the stop")
        pos.stop = round(new_stop, digits)
        self.db.commit()

    def close_part(self, pos: Position, units: int, price: float, now: datetime) -> float:
        from app.risk.engine import usd
        lots = self.lots_for(pos.instrument, int(min(units, pos.units - 1)))
        if lots <= 0:
            return 0.0  # below the broker's smallest size: keep the whole trade
        self._trade_action({"actionType": "POSITION_PARTIAL", "positionId": str(pos.broker_trade_id), "volume": lots},
                           "close part of the trade")
        done = int(round(lots * self._contract(pos.instrument)))
        pnl = usd(pos.instrument, (price - float(pos.entry_price)) * pos.direction * done, price)  # estimate; the final
        pos.units -= done  # result is rebuilt from the broker's deals when the trade closes
        pos.partial_pnl_usd = round(float(pos.partial_pnl_usd or 0) + pnl, 2)
        self.db.commit()
        return pnl

    def sync_closed(self, pos: Position, reason: str | None = None) -> Position:
        """Record a position the broker has closed, from the broker's own deals."""
        deals = self._get(f"/history-deals/position/{pos.broker_trade_id}")
        outs = [d for d in deals if d.get("entryType") in ("DEAL_ENTRY_OUT", "DEAL_ENTRY_OUT_BY", "DEAL_ENTRY_INOUT")]
        if not outs:
            raise BrokerError(f"Trade {pos.broker_trade_id} is not open at the broker but not reported closed either.")
        vol = sum(float(d.get("volume") or 0) for d in outs)
        price = (sum(float(d["price"]) * float(d.get("volume") or 0) for d in outs) / vol) if vol else float(outs[-1]["price"])
        pnl = sum(float(d.get("profit") or 0) + float(d.get("swap") or 0) + float(d.get("commission") or 0) for d in deals)
        last = max(outs, key=lambda d: d.get("time") or "")
        when = parse_time(last["time"]) if last.get("time") else datetime.now(timezone.utc)
        self._record_close(pos, price, pnl, reason or self.close_reason(pos, price), when, 0.0)
        return pos


    # ---------- prices (used for instruments the platform's own data account doesn't price) ----------
    page_size = 1000

    def _md(self) -> httpx.Client:
        if not hasattr(self, "_mdc"):
            self._mdc = httpx.Client(base_url=market_data_host(self.region), timeout=self._c.timeout,
                                     transport=self._transport, headers=dict(self._c.headers))
        return self._mdc

    def get_quotes(self, instruments: list[str]) -> list[Quote]:
        out = []
        for inst in instruments:
            if inst not in CATALOGUE:
                continue
            try:
                p = self._get(f"/symbols/{self.symbol(inst)}/current-price", params={"keepSubscription": "true"})
            except BrokerError:
                continue
            if p.get("bid") is None or p.get("ask") is None:
                continue
            t = parse_time(p["time"]) if p.get("time") else datetime.now(timezone.utc)
            out.append(Quote(inst, t, float(p["bid"]), float(p["ask"]), True))
        return out

    def _candles(self, instrument: str, granularity: str, start: datetime | None, limit: int) -> list[Bar]:
        params = {"limit": min(max(limit, 1), 1000)}
        if start is not None:
            params["startTime"] = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        try:
            r = self._md().get(f"/users/current/accounts/{self.account_id}/historical-market-data/symbols/"
                               f"{self.symbol(instrument)}/timeframes/{TIMEFRAME_NAMES[granularity]}/candles", params=params)
        except httpx.HTTPError:
            raise BrokerError("Could not reach MetaApi's price history.")
        if r.status_code == 404:
            return []
        if r.status_code >= 400:
            raise BrokerError(f"MetaApi price history error: {_err(r)}")
        step, now = TIMEFRAMES[granularity], datetime.now(timezone.utc)
        digits = int(self.spec(instrument).get("digits") or 5)
        bars = []
        for c in r.json() or []:
            t = parse_time(c["time"])
            spread = float(c["spread"]) * 10 ** -digits if c.get("spread") is not None else None
            bars.append(Bar(t, float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]),
                            int(c.get("tickVolume") or 0), t + step <= now, spread))
        return sorted(bars, key=lambda b: b.time)

    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Bar]:
        return self._candles(instrument, granularity, None, count)[-count:]

    def get_candles_page(self, instrument: str, granularity: str, start: datetime, count: int = 1000,
                         include_first: bool = True) -> list[Bar]:
        """History from `start` forwards. MetaApi reads backwards from a time, so ask for the window that ends
        `count` candles after `start`; skip empty stretches before the broker's history begins."""
        step, now = TIMEFRAMES[granularity], datetime.now(timezone.utc)
        n = min(count, 1000)
        frm = start
        while frm < now:
            end = min(frm + step * n, now)
            bars = [b for b in self._candles(instrument, granularity, end, n)
                    if b.time > start or (include_first and b.time == start)]
            if bars:
                return bars
            frm = end
        return []

    def test_connection(self) -> dict:
        return {"ok": True, "account": self.summary().currency}
