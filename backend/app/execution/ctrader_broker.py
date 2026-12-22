"""cTrader accounts through Spotware's Open API (JSON over a secure WebSocket). Same rules as OANDA:
- Every order carries our client id as its cTrader `label`. Before sending, and after any unclear result,
  we look for an open position with that label, so an order is never sent twice.
- A position is recorded only from cTrader's own fill (price, volume, stop, target).
- Stop-loss and take-profit go with the order (as distances), so cTrader holds them even if this app is offline.
- Volume is rounded DOWN to the symbol's step: the real risk is never more than the risk engine allowed.
Each user connects their own cTrader ID (OAuth). Tokens are stored encrypted; the access token is refreshed
before it runs out, and the new pair is saved at once (cTrader rotates the refresh token).
"""
import itertools
import json
import time
import weakref
from datetime import datetime, timedelta, timezone
from math import floor

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Position
from app.execution.broker import limit_meta
from app.execution.oanda_broker import (ID_RE, AccountSummary, BrokerError, BrokerRejected, BrokerUncertain,
                                        RealBroker)
from app.market_data.instruments import ALL as CATALOGUE_ALL, MAJORS

HOSTS = {"live": "wss://live.ctraderapi.com:5036", "practice": "wss://demo.ctraderapi.com:5036"}
TOKEN_URL = "https://openapi.ctrader.com/apps/token"
AUTH_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"

# payload types (Spotware Open API)
APP_AUTH, APP_AUTH_RES = 2100, 2101
ACCOUNT_AUTH, ACCOUNT_AUTH_RES = 2102, 2103
NEW_ORDER = 2106
AMEND_SLTP = 2110
CLOSE_POSITION = 2111
ASSET_LIST, ASSET_LIST_RES = 2112, 2113
SYMBOLS_LIST, SYMBOLS_LIST_RES = 2114, 2115
SYMBOL_BY_ID, SYMBOL_BY_ID_RES = 2116, 2117
TRADER, TRADER_RES = 2121, 2122
RECONCILE, RECONCILE_RES = 2124, 2125
EXECUTION_EVENT = 2126
ORDER_ERROR_EVENT = 2132
ERROR_RES = 2142
ACCOUNTS_BY_TOKEN, ACCOUNTS_BY_TOKEN_RES = 2149, 2150
DEALS_BY_POSITION, DEALS_BY_POSITION_RES = 2179, 2180
UNREALIZED, UNREALIZED_RES = 2187, 2188
COMMON_ERROR = 50
HEARTBEAT = 51

ACCEPTED, FILLED, REJECTED, CANCELLED, EXPIRED = 2, 3, 7, 5, 6
BUY, SELL = 1, 2
MARKET, LIMIT = 1, 2
GOOD_TILL_DATE = 1
CANCEL_ORDER = 2108


class CTraderError(BrokerError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class WsTransport:
    """A real WebSocket to cTrader. Tests pass a fake with the same send/recv/close."""

    def __init__(self, url: str, timeout: float = 10.0):
        from websockets.sync.client import connect
        try:
            self.ws = connect(url, open_timeout=timeout, close_timeout=2, max_size=8 * 2**20)
        except Exception:
            raise BrokerUncertain("Could not reach cTrader.")

    def send(self, text: str) -> None:
        self.ws.send(text)

    def recv(self, timeout: float) -> str:
        return self.ws.recv(timeout=timeout)

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class Session_:
    """One authorised connection: app auth, then requests matched to answers by clientMsgId."""

    def __init__(self, transport, client_id: str, client_secret: str):
        self.t, self._ids = transport, itertools.count(1)
        self.request(APP_AUTH, {"clientId": client_id, "clientSecret": client_secret}, {APP_AUTH_RES})

    def _send(self, pt: int, payload: dict) -> str:
        mid = f"fx{next(self._ids)}"
        try:
            self.t.send(json.dumps({"clientMsgId": mid, "payloadType": pt, "payload": payload}))
        except Exception:
            raise BrokerUncertain("The connection to cTrader dropped.")
        return mid

    def _next(self, deadline: float) -> dict:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        try:
            raw = self.t.recv(timeout=left)
        except TimeoutError:
            raise
        except Exception:
            raise BrokerUncertain("The connection to cTrader dropped.")
        return json.loads(raw)

    @staticmethod
    def _raise(m: dict) -> None:
        p = m.get("payload") or {}
        code = str(p.get("errorCode") or "")
        raise CTraderError(f"cTrader: {p.get('description') or code or 'error'}"[:300], code)

    def request(self, pt: int, payload: dict, expect: set[int], timeout: float = 15.0) -> dict:
        mid = self._send(pt, payload)
        deadline = time.monotonic() + timeout
        while True:
            try:
                m = self._next(deadline)
            except TimeoutError:
                raise BrokerUncertain("cTrader did not answer in time.")
            if m.get("payloadType") == HEARTBEAT or m.get("clientMsgId") != mid:
                continue
            if m.get("payloadType") in (ERROR_RES, COMMON_ERROR, ORDER_ERROR_EVENT):
                self._raise(m)
            if m.get("payloadType") in expect:
                return m.get("payload") or {}

    def execute(self, pt: int, payload: dict, timeout: float = 20.0, done: tuple = (FILLED,)) -> dict:
        """Send an order request; wait for its FILLED (or `done`) execution event. Raises BrokerRejected on a clear no."""
        mid = self._send(pt, payload)
        deadline = time.monotonic() + timeout
        while True:
            try:
                m = self._next(deadline)
            except TimeoutError:
                raise BrokerUncertain("cTrader did not confirm the order in time.")
            if m.get("clientMsgId") != mid:
                continue
            if m.get("payloadType") in (ERROR_RES, COMMON_ERROR, ORDER_ERROR_EVENT):
                p = m.get("payload") or {}
                raise BrokerRejected(f"cTrader rejected it: {p.get('description') or p.get('errorCode') or 'error'}"[:300])
            if m.get("payloadType") == EXECUTION_EVENT:
                p = m.get("payload") or {}
                et = p.get("executionType")
                if et in done:
                    return p
                if et in (REJECTED, CANCELLED, EXPIRED):
                    why = (p.get("order") or {}).get("orderStatus") or p.get("errorCode") or et
                    raise BrokerRejected(f"cTrader did not fill the order ({why}).")

    def close(self) -> None:
        self.t.close()


# ---------------- OAuth (each user's own cTrader ID) ----------------

def _token_call(method: str, params: dict, transport: httpx.BaseTransport | None = None) -> dict:
    try:
        with httpx.Client(timeout=20, transport=transport) as c:
            r = c.request(method, TOKEN_URL, params=params, headers={"Accept": "application/json"})
    except httpx.HTTPError:
        raise BrokerError("Could not reach cTrader to sign in.")
    try:
        j = r.json()
    except ValueError:
        raise BrokerError(f"cTrader sign-in failed (HTTP {r.status_code}).")
    if r.status_code >= 400 or j.get("errorCode") or not j.get("accessToken"):
        raise BrokerError(f"cTrader sign-in failed: {j.get('description') or j.get('errorCode') or r.status_code}")
    return {"access": j["accessToken"], "refresh": j.get("refreshToken", ""),
            "expires_at": int(time.time()) + int(j.get("expiresIn") or 2_592_000)}


def exchange_code(code: str, redirect_uri: str, client_id: str, client_secret: str, transport=None) -> dict:
    return _token_call("GET", {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                               "client_id": client_id, "client_secret": client_secret}, transport)


def refresh_tokens(refresh: str, client_id: str, client_secret: str, transport=None) -> dict:
    return _token_call("POST", {"grant_type": "refresh_token", "refresh_token": refresh,
                                "client_id": client_id, "client_secret": client_secret}, transport)


def list_accounts(access: str, client_id: str, client_secret: str, transport_factory=None) -> list[dict]:
    t = (transport_factory or WsTransport)(HOSTS["live"])
    try:
        s = Session_(t, client_id, client_secret)
        res = s.request(ACCOUNTS_BY_TOKEN, {"accessToken": access}, {ACCOUNTS_BY_TOKEN_RES})
        return res.get("ctidTraderAccount") or []
    finally:
        t.close()


def _iso(ms: int | None) -> str:
    when = datetime.fromtimestamp((ms or 0) / 1000, tz=timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


class CTraderBroker(RealBroker):
    title = "cTrader"

    def __init__(self, db: Session, tokens: dict, account_id: str, environment: str, client_id: str,
                 client_secret: str, save_tokens=None, transport_factory=None, http_transport=None,
                 allow_live: bool = False):
        if environment not in ("practice", "live") or (environment == "live" and not allow_live):
            raise BrokerError("Only demo accounts are allowed here.")
        if not client_id or not client_secret:
            raise BrokerError("cTrader isn't set up on this platform (no CTRADER_CLIENT_ID / CTRADER_CLIENT_SECRET).")
        self.live = environment == "live"
        self.name = "ctrader_live" if self.live else "ctrader_practice"
        self.db, self.account_id, self.env = db, int(account_id), environment
        self.tokens, self.cid, self.secret = dict(tokens), client_id, client_secret
        self.save_tokens, self._tf, self._ht = save_tokens, transport_factory or WsTransport, http_transport
        self._s: Session_ | None = None
        self._symbols: dict[str, int] | None = None
        self._spec: dict[int, dict] = {}
        self._fin = weakref.finalize(self, lambda: None)

    # ---------- session ----------
    def _refresh(self) -> None:
        new = refresh_tokens(self.tokens["refresh"], self.cid, self.secret, self._ht)
        old = dict(self.tokens)
        self.tokens.update(new)
        if self.save_tokens:
            self.save_tokens(old, dict(self.tokens))

    def session(self) -> Session_:
        if self._s is not None:
            return self._s
        if self.tokens.get("expires_at", 0) - time.time() < 2 * 86400 and self.tokens.get("refresh"):
            self._refresh()
        t = self._tf(HOSTS[self.env])
        try:
            s = Session_(t, self.cid, self.secret)
            try:
                s.request(ACCOUNT_AUTH, {"ctidTraderAccountId": self.account_id, "accessToken": self.tokens["access"]},
                          {ACCOUNT_AUTH_RES})
            except CTraderError as e:
                if "TOKEN" not in e.code or not self.tokens.get("refresh"):
                    raise
                self._refresh()
                s.request(ACCOUNT_AUTH, {"ctidTraderAccountId": self.account_id, "accessToken": self.tokens["access"]},
                          {ACCOUNT_AUTH_RES})
        except Exception:
            t.close()
            raise
        self._s = s
        self._fin.detach()
        self._fin = weakref.finalize(self, s.close)
        return s

    def close_session(self) -> None:
        if self._s is not None:
            self._s.close()
            self._s = None

    def _req(self, pt: int, payload: dict, expect: int) -> dict:
        return self.session().request(pt, {"ctidTraderAccountId": self.account_id, **payload}, {expect})

    # ---------- symbols ----------
    def symbols(self) -> dict[str, int]:
        if self._symbols is None:
            rows = self._req(SYMBOLS_LIST, {}, SYMBOLS_LIST_RES).get("symbol") or []
            out: dict[str, int] = {}
            for inst in CATALOGUE_ALL:
                want = inst.replace("_", "")
                exact = [r for r in rows if r.get("symbolName", "").upper() == want]
                loose = [r for r in rows if r.get("symbolName", "").upper().replace(".", "").startswith(want)]
                pick = (exact or loose or [None])[0]
                if pick:
                    out[inst] = int(pick["symbolId"])
            self._symbols = out
        return self._symbols

    def instrument_of(self, symbol_id: int) -> str | None:
        return next((k for k, v in self.symbols().items() if v == int(symbol_id)), None)

    def spec(self, instrument: str) -> dict:
        sid = self.symbols().get(instrument)
        if sid is None:
            raise BrokerRejected(f"This cTrader account doesn't offer {instrument.replace('_', '/')}.")
        if sid not in self._spec:
            rows = self._req(SYMBOL_BY_ID, {"symbolId": [sid]}, SYMBOL_BY_ID_RES).get("symbol") or []
            if not rows:
                raise BrokerError(f"cTrader gave no details for {instrument}.")
            self._spec[sid] = rows[0]
        return self._spec[sid]

    def instrument_specs(self, instruments: list[str]) -> dict:
        """Real contract details from cTrader. Volumes in cTrader are in 1/100 of a unit."""
        out = {}
        names = {}
        for inst in instruments:
            sid = self.symbols().get(inst)
            if sid is None:
                out[inst] = {"available": False}
                continue
            sp = self.spec(inst)
            names[inst] = sid
            out[inst] = {"available": sp.get("tradingMode", "ENABLED") in ("ENABLED", 0, None), "broker_symbol": str(sid),
                         "min_units": int(sp.get("minVolume") or 100) / 100, "unit_step": int(sp.get("stepVolume") or 100) / 100,
                         "max_units": (int(sp["maxVolume"]) / 100) if sp.get("maxVolume") else None,
                         "contract_size": int(sp.get("lotSize") or 10000000) / 100, "digits": sp.get("digits"),
                         "pip": 10 ** -int(sp["pipPosition"]) if sp.get("pipPosition") is not None else None,
                         "swap_long": sp.get("swapLong"), "swap_short": sp.get("swapShort"),
                         "commission": sp.get("commission"), "source": "cTrader"}
        return out

    # ---------- account ----------
    def summary(self) -> AccountSummary:
        tr = self._req(TRADER, {}, TRADER_RES).get("trader") or {}
        md = int(tr.get("moneyDigits") or 2)
        balance = int(tr.get("balance") or 0) / 10**md
        assets = self._req(ASSET_LIST, {}, ASSET_LIST_RES).get("asset") or []
        ccy = next((a.get("name") for a in assets if a.get("assetId") == tr.get("depositAssetId")), "") or ""
        rec = self._req(RECONCILE, {}, RECONCILE_RES)
        positions = rec.get("position") or []
        used = sum(int(p.get("usedMargin") or 0) / 10 ** int(p.get("moneyDigits") or md) for p in positions)
        upl = 0.0
        if positions:
            u = self._req(UNREALIZED, {}, UNREALIZED_RES)
            umd = int(u.get("moneyDigits") or md)
            upl = sum(int(x.get("netUnrealizedPnL") or 0) for x in u.get("positionUnrealizedPnL") or []) / 10**umd
        nav = balance + upl
        return AccountSummary(ccy, balance, nav, upl, used, nav - used, len(positions))

    def _positions(self) -> list[dict]:
        return self._req(RECONCILE, {}, RECONCILE_RES).get("position") or []

    def _as_trade(self, p: dict) -> dict:
        td = p.get("tradeData") or {}
        inst = self.instrument_of(td.get("symbolId", 0)) or str(td.get("symbolId"))
        units = int(td.get("volume") or 0) // 100
        sign = 1 if td.get("tradeSide") == BUY else -1
        return {"id": str(p["positionId"]), "instrument": inst, "currentUnits": str(units * sign), "price": p.get("price"),
                "openTime": _iso(td.get("openTimestamp")),
                "clientExtensions": {"id": td.get("label") or "", "comment": td.get("comment") or ""},
                "stopLossOrder": {"price": p["stopLoss"]} if p.get("stopLoss") else None,
                "takeProfitOrder": {"price": p["takeProfit"]} if p.get("takeProfit") else None}

    def open_trades(self) -> list[dict]:
        return [self._as_trade(p) for p in self._positions()]

    def _find_by_label(self, label: str) -> dict | None:
        return next((p for p in self._positions() if (p.get("tradeData") or {}).get("label") == label), None)

    # ---------- orders ----------
    def volume_for(self, instrument: str, units: int) -> int:
        """Units -> cTrader volume (1/100 of a unit), rounded DOWN to the step. 0 if below the minimum."""
        sp = self.spec(instrument)
        step = int(sp.get("stepVolume") or 100000)
        vol = floor(units * 100 / step) * step
        if sp.get("maxVolume"):
            vol = min(vol, int(sp["maxVolume"]))
        return vol if vol >= int(sp.get("minVolume") or step) else 0

    def _record_open(self, p: dict, client_order_id, meta, instrument, risk_usd, quote, plan_stop, plan_target) -> Position:
        td = p.get("tradeData") or {}
        md = int(p.get("moneyDigits") or 2)
        pos = Position(client_order_id=client_order_id, simulated=False, broker=self.name,
                       broker_trade_id=str(p["positionId"]), strategy=meta["strategy"], version=meta["version"],
                       instrument=instrument, direction=1 if td.get("tradeSide") == BUY else -1,
                       units=int(td.get("volume") or 0) // 100, entry_price=float(p["price"]),
                       stop=float(p.get("stopLoss") or plan_stop),
                       target=float(p["takeProfit"]) if p.get("takeProfit") else plan_target,
                       risk_usd=round(risk_usd, 2), max_hours=meta.get("max_hours"),
                       entry_spread=(quote["ask"] - quote["bid"]) if quote else 0.0, reason=meta.get("reason", ""),
                       status="open", opened_at=datetime.fromtimestamp((td.get("openTimestamp") or time.time() * 1000) / 1000, tz=timezone.utc),
                       checked_until=datetime.now(timezone.utc),
                       cost_usd=round(abs(int(p.get("commission") or 0)) / 10**md, 2))
        self.db.add(pos)
        self.db.commit()
        return pos

    def open(self, *, client_order_id, instrument, direction, units, stop, target, quote, meta, now):
        self._check_live()
        if not ID_RE.match(client_order_id) or len(client_order_id) > 50:
            raise BrokerRejected("Invalid client order id.")
        local = self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        if local:
            return local
        from app.risk.engine import usd
        entry = quote["ask"] if direction == 1 else quote["bid"]
        per_unit = abs(entry - stop)
        existing = self._find_by_label(client_order_id)
        if existing:
            sent = int((existing.get("tradeData") or {}).get("volume") or 0) // 100
            return self._record_open(existing, client_order_id, meta, instrument, sent * usd(instrument, per_unit, stop),
                                     quote, stop, target)
        vol = self.volume_for(instrument, units)
        if vol <= 0:
            raise BrokerRejected(f"{units} units is below this broker's smallest trade size, so no order was sent. "
                                 "A bigger account or a higher risk per trade is needed for this broker.")
        risk_usd = (vol // 100) * usd(instrument, per_unit, stop)
        self._guard(instrument, vol // 100, risk_usd)
        digits = int(self.spec(instrument).get("digits") or (3 if instrument.endswith("JPY") else 5))
        tick = 10 ** max(0, 5 - digits)  # relative distances are in 1/100000 of a price unit, on the price grid

        def rel(dist: float) -> int:
            return max(tick, int(round(dist * 100000 / tick)) * tick)

        order = {"ctidTraderAccountId": self.account_id, "symbolId": self.symbols()[instrument], "orderType": MARKET,
                 "tradeSide": BUY if direction == 1 else SELL, "volume": vol, "relativeStopLoss": rel(per_unit),
                 "label": client_order_id, "comment": f"{meta['strategy']} v{meta['version']}"[:100]}
        if target is not None:
            order["relativeTakeProfit"] = rel(abs(target - entry))
        try:
            ev = self.session().execute(NEW_ORDER, order)
        except BrokerUncertain as e:
            return self._after_doubt(client_order_id, meta, instrument, risk_usd, quote, stop, target, str(e))
        p = ev.get("position") or {}
        if not p.get("positionId") or not p.get("price"):
            fresh = self._after_doubt(client_order_id, meta, instrument, risk_usd, quote, stop, target,
                                      "cTrader answered without the position.")
            return fresh
        fresh = self._find_by_label(client_order_id) or p  # confirm against cTrader's own record (stop/target set)
        return self._record_open(fresh, client_order_id, meta, instrument, risk_usd, quote, stop, target)

    def _after_doubt(self, client_order_id, meta, instrument, risk_usd, quote, stop, target, why):
        try:
            self.close_session()
            p = self._find_by_label(client_order_id)
        except BrokerError:
            p = None
        if p:
            return self._record_open(p, client_order_id, meta, instrument, risk_usd, quote, stop, target)
        raise BrokerUncertain(f"{why} No position found yet. Reconciliation will check again.")

    # ---------- limit orders ----------
    def _orders(self) -> list[dict]:
        return self._req(RECONCILE, {}, RECONCILE_RES).get("order") or []

    def _find_order(self, po) -> dict | None:
        for o in self._orders():
            if (o.get("tradeData") or {}).get("label") == po.client_order_id or \
                    (po.broker_order_id and str(o.get("orderId")) == str(po.broker_order_id)):
                return o
        return None

    def place_limit(self, po) -> None:
        self._check_live()
        coid = po.client_order_id
        if not ID_RE.match(coid) or len(coid) > 50:
            raise BrokerRejected("Invalid client order id.")
        vol = self.volume_for(po.instrument, int(float(po.units)))
        if vol <= 0:
            raise BrokerRejected(f"{int(float(po.units))} units is below this broker's smallest trade size.")
        self._guard(po.instrument, vol // 100, float(po.risk_usd))
        digits = int(self.spec(po.instrument).get("digits") or (3 if po.instrument.endswith("JPY") else 5))
        order = {"ctidTraderAccountId": self.account_id, "symbolId": self.symbols()[po.instrument], "orderType": LIMIT,
                 "tradeSide": BUY if int(po.direction) == 1 else SELL, "volume": vol,
                 "limitPrice": round(float(po.entry), digits), "stopLoss": round(float(po.stop), digits),
                 "timeInForce": GOOD_TILL_DATE, "expirationTimestamp": int(po.expires_at.timestamp() * 1000),
                 "label": coid, "comment": f"{po.strategy} v{po.version}"[:100]}
        if po.target is not None:
            order["takeProfit"] = round(float(po.target), digits)
        try:
            ev = self.session().execute(NEW_ORDER, order, done=(ACCEPTED,))
        except BrokerUncertain:
            self.close_session()
            o = self._find_order(po)
            if o:
                po.broker_order_id = str(o.get("orderId"))
                self.db.commit()
                return
            raise
        po.broker_order_id = str((ev.get("order") or {}).get("orderId") or "") or None
        self.db.commit()

    def limit_state(self, po, now, bars=None, quote=None) -> str:
        local = self.db.scalar(select(Position).where(Position.client_order_id == po.client_order_id))
        if local is not None:
            po.position_id = local.id
            return "filled"
        p = self._find_by_label(po.client_order_id)
        if p:
            from app.risk.engine import usd
            units = int((p.get("tradeData") or {}).get("volume") or 0) // 100
            risk = units * usd(po.instrument, abs(float(p["price"]) - float(po.stop)), float(po.stop))
            pos = self._record_open(p, po.client_order_id, limit_meta(po), po.instrument, risk, None, float(po.stop),
                                    None if po.target is None else float(po.target))
            po.position_id = pos.id
            self.db.commit()
            return "filled"
        return "pending" if self._find_order(po) else "gone"

    def cancel_limit(self, po) -> None:
        oid = po.broker_order_id or (self._find_order(po) or {}).get("orderId")
        if not oid:
            return
        try:
            self.session().execute(CANCEL_ORDER, {"ctidTraderAccountId": self.account_id, "orderId": int(oid)},
                                   done=(CANCELLED,))
        except BrokerRejected:
            if self._find_order(po):  # still there: a real failure
                raise BrokerError("cTrader could not cancel the limit order.")

    def close(self, pos: Position, price: float | None, reason: str, now: datetime) -> Position:
        if pos.status != "open":
            return pos
        p = next((x for x in self._positions() if str(x.get("positionId")) == str(pos.broker_trade_id)), None)
        if p is None:
            return self.sync_closed(pos)  # already closed at cTrader (stop/target hit)
        vol = int((p.get("tradeData") or {}).get("volume") or 0)
        try:
            self.session().execute(CLOSE_POSITION, {"ctidTraderAccountId": self.account_id,
                                                    "positionId": int(pos.broker_trade_id), "volume": vol})
        except BrokerRejected as e:
            raise BrokerError(f"cTrader could not close the trade: {e}")
        return self.sync_closed(pos, reason)

    def move_stop(self, pos: Position, new_stop: float) -> None:
        payload = {"ctidTraderAccountId": self.account_id, "positionId": int(pos.broker_trade_id), "stopLoss": new_stop}
        if pos.target is not None:
            payload["takeProfit"] = float(pos.target)  # cTrader removes a target that is not re-sent
        try:
            self.session().request(AMEND_SLTP, payload, {EXECUTION_EVENT})
        except BrokerRejected as e:
            raise BrokerError(f"cTrader did not move the stop: {e}")
        p = next((x for x in self._positions() if str(x.get("positionId")) == str(pos.broker_trade_id)), None)
        got = (p or {}).get("stopLoss")
        if got is None or abs(float(got) - new_stop) > abs(new_stop) * 1e-4:
            raise BrokerError("cTrader did not confirm the new stop.")
        pos.stop = float(got)
        self.db.commit()

    def close_part(self, pos: Position, units: int, price: float, now: datetime) -> float:
        from app.risk.engine import usd
        vol = self.volume_for(pos.instrument, int(min(units, pos.units - 1)))
        if vol <= 0:
            return 0.0
        try:
            self.session().execute(CLOSE_POSITION, {"ctidTraderAccountId": self.account_id,
                                                    "positionId": int(pos.broker_trade_id), "volume": vol})
        except BrokerRejected as e:
            raise BrokerError(f"cTrader could not close part of the trade: {e}")
        done = vol // 100
        pnl = usd(pos.instrument, (price - float(pos.entry_price)) * pos.direction * done, price)  # estimate; final
        pos.units -= done  # result comes from cTrader's deals at the close
        pos.partial_pnl_usd = round(float(pos.partial_pnl_usd or 0) + pnl, 2)
        self.db.commit()
        return pnl

    def sync_closed(self, pos: Position, reason: str | None = None) -> Position:
        """Record a position cTrader has closed, from cTrader's own deals."""
        start = (pos.opened_at or datetime.now(timezone.utc)) - timedelta(minutes=5)
        end = datetime.now(timezone.utc) + timedelta(minutes=1)
        deals, cur = [], start
        while cur < end:  # cTrader limits each request to about a week
            nxt = min(end, cur + timedelta(days=6))
            res = self._req(DEALS_BY_POSITION, {"positionId": int(pos.broker_trade_id),
                                                "fromTimestamp": int(cur.timestamp() * 1000),
                                                "toTimestamp": int(nxt.timestamp() * 1000)}, DEALS_BY_POSITION_RES)
            deals += res.get("deal") or []
            cur = nxt
        closes = [d for d in deals if d.get("closePositionDetail")]
        if not closes:
            raise BrokerError(f"Trade {pos.broker_trade_id} is not open at cTrader but not reported closed either.")
        vol = sum(int(d.get("filledVolume") or d.get("volume") or 0) for d in closes)
        price = (sum(float(d["executionPrice"]) * int(d.get("filledVolume") or d.get("volume") or 0) for d in closes) / vol
                 if vol else float(closes[-1]["executionPrice"]))
        pnl = 0.0
        for d in deals:
            md = int(d.get("moneyDigits") or (d.get("closePositionDetail") or {}).get("moneyDigits") or 2)
            pnl += int(d.get("commission") or 0) / 10**md
            cd = d.get("closePositionDetail")
            if cd:
                cmd = int(cd.get("moneyDigits") or md)
                pnl += (int(cd.get("grossProfit") or 0) + int(cd.get("swap") or 0)) / 10**cmd
        last = max(closes, key=lambda d: int(d.get("executionTimestamp") or d.get("createTimestamp") or 0))
        ts = last.get("executionTimestamp") or last.get("createTimestamp")
        when = datetime.fromtimestamp(int(ts) / 1000, tz=timezone.utc) if ts else datetime.now(timezone.utc)
        self._record_close(pos, price, pnl, reason or self.close_reason(pos, price), when, 0.0)
        return pos
