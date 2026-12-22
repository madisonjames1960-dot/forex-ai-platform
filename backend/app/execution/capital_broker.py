"""Capital.com accounts through Capital.com's own REST API (open-api.capital.com), with the user's own API key.

Same rules as the other adapters, adapted to what Capital.com offers:
- Capital.com has no client order id. So before sending, and after any unclear result, we look for an open
  position on the same market and direction that this platform has not recorded and that was opened at or
  after the signal's candle. If there is one, it is ours and we record it instead of sending again.
  (The account should be used only by this platform; anything else open there is reported as unknown.)
- A position is recorded only from Capital.com's own records (deal confirmation + position: price, size).
- Stop-loss and take-profit go with the order, so Capital.com holds them even if this app is offline.
- Size is rounded DOWN to the market's size step, so the real risk is never more than the risk engine allowed.
- Partial closes are not offered by this API, so partial take-profit is skipped here (the whole trade stays).

Each user's identifier (login email), API key and API key password are stored encrypted, because a
Capital.com session lasts only 10 minutes and has to be renewed. Sessions are reused while they are fresh.
"""
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from math import floor

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Position
from app.execution.broker import limit_meta
from app.execution.oanda_broker import AccountSummary, BrokerError, BrokerRejected, BrokerUncertain, RealBroker
from app.market_data.adapters.oanda import parse_time
from app.market_data.base import Bar, Quote
from app.market_data.instruments import CATALOGUE, TIMEFRAMES

HOSTS = {"practice": "https://demo-api-capital.backend-capital.com",
         "live": "https://api-capital.backend-capital.com"}
SPECIAL_EPICS = {"XAU_USD": "GOLD", "XAG_USD": "SILVER", "BTC_USD": "BTCUSD"}
EPIC_RE = re.compile(r"^[A-Z0-9._-]{2,40}$")
SESSION_REUSE = 8 * 60  # Capital.com ends a session after 10 minutes without use
CLIENT_TS_RE = re.compile(r"-(\d{9,11})$")
RESOLUTIONS = {"M1": "MINUTE", "M5": "MINUTE_5", "M15": "MINUTE_15", "M30": "MINUTE_30", "H1": "HOUR",
               "H4": "HOUR_4", "D": "DAY", "W": "WEEK"}

_sessions: dict[str, tuple[str, str, float]] = {}  # key -> (CST, X-SECURITY-TOKEN, last used)
_lock = threading.Lock()


def epic_for(instrument: str) -> str:
    return SPECIAL_EPICS.get(instrument, instrument.replace("_", ""))


def instrument_for(epic: str) -> str | None:
    for inst, e in SPECIAL_EPICS.items():
        if e == epic:
            return inst
    inst = f"{epic[:3]}_{epic[3:6]}" if len(epic) == 6 else epic
    return inst if inst in CATALOGUE else None


def _err(r: httpx.Response) -> str:
    try:
        j = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    return str(j.get("errorCode") or j.get("message") or f"HTTP {r.status_code}")[:300]


def _num(v) -> float | None:
    """Capital.com gives some values as numbers and dealing rules as {unit, value}."""
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _utc(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    if not s.endswith("Z") and "+" not in s[10:]:
        s += "Z"
    try:
        return parse_time(s)
    except (ValueError, TypeError):
        return None


class CapitalBroker(RealBroker):
    title = "Capital.com"

    def __init__(self, db: Session, creds: dict, account_id: str, environment: str = "practice",
                 transport: httpx.BaseTransport | None = None, timeout: float = 15.0, allow_live: bool = False):
        if environment not in ("practice", "live") or (environment == "live" and not allow_live):
            raise BrokerError("Only demo accounts are allowed here.")
        if not creds.get("identifier") or not creds.get("api_key") or not creds.get("password"):
            raise BrokerError("Capital.com login details are missing. Connect the account again.")
        self.live = environment == "live"
        self.name = "capital_live" if self.live else "capital_practice"
        self.db, self.account_id, self.environment, self._creds = db, account_id, environment, creds
        self._c = httpx.Client(base_url=HOSTS[environment], timeout=timeout, transport=transport,
                               headers={"Content-Type": "application/json"})
        self._spec: dict[str, dict] = {}
        self._key = hashlib.sha256(json.dumps([environment, creds["identifier"], creds["api_key"], account_id]).encode()).hexdigest()

    # ---------- session ----------
    def _login(self) -> tuple[str, str]:
        try:
            r = self._c.post("/api/v1/session", headers={"X-CAP-API-KEY": self._creds["api_key"]},
                             json={"identifier": self._creds["identifier"], "password": self._creds["password"],
                                   "encryptedPassword": False})
        except httpx.HTTPError:
            raise BrokerError("Could not reach Capital.com.")
        if r.status_code in (400, 401, 403):
            raise BrokerError(f"Capital.com refused the login ({_err(r)}). Check the email, API key and API key password.")
        if r.status_code == 429:
            raise BrokerError("Capital.com is limiting sign-ins right now. Try again in a few minutes.")
        if r.status_code >= 400:
            raise BrokerError(f"Capital.com error: {_err(r)}")
        cst, xst = r.headers.get("CST"), r.headers.get("X-SECURITY-TOKEN")
        if not cst or not xst:
            raise BrokerError("Capital.com gave an unexpected sign-in answer.")
        try:
            body = r.json()
        except ValueError:
            body = {}
        current = str(body.get("currentAccountId") or "")
        if self.account_id and current and current != self.account_id:
            r2 = self._c.put("/api/v1/session", json={"accountId": self.account_id},
                             headers={"CST": cst, "X-SECURITY-TOKEN": xst})
            if r2.status_code >= 400:
                raise BrokerError(f"Capital.com could not switch to account {self.account_id}: {_err(r2)}")
            xst = r2.headers.get("X-SECURITY-TOKEN") or xst
        return cst, xst

    def _tokens(self, fresh: bool = False) -> tuple[str, str]:
        with _lock:
            got = _sessions.get(self._key)
            if got and not fresh and time.monotonic() - got[2] < SESSION_REUSE:
                _sessions[self._key] = (got[0], got[1], time.monotonic())
                return got[0], got[1]
        cst, xst = self._login()
        with _lock:
            _sessions[self._key] = (cst, xst, time.monotonic())
        return cst, xst

    def session_info(self) -> dict:
        """Sign in and return Capital.com's session answer (accounts list). Used when connecting."""
        try:
            r = self._c.post("/api/v1/session", headers={"X-CAP-API-KEY": self._creds["api_key"]},
                             json={"identifier": self._creds["identifier"], "password": self._creds["password"],
                                   "encryptedPassword": False})
        except httpx.HTTPError:
            raise BrokerError("Could not reach Capital.com.")
        if r.status_code >= 400:
            raise BrokerError(f"Capital.com refused the login ({_err(r)}). Check the email, API key and API key password.")
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.headers.get("CST") and r.headers.get("X-SECURITY-TOKEN"):
            with _lock:
                if not self.account_id or str(body.get("currentAccountId") or "") == self.account_id:
                    _sessions[self._key] = (r.headers["CST"], r.headers["X-SECURITY-TOKEN"], time.monotonic())
        return body

    # ---------- low level ----------
    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        for attempt in (0, 1):
            cst, xst = self._tokens(fresh=attempt == 1)
            try:
                r = self._c.request(method, f"/api/v1{path}", headers={"CST": cst, "X-SECURITY-TOKEN": xst}, **kw)
            except httpx.TimeoutException:
                raise BrokerUncertain("Capital.com did not answer in time.")
            except httpx.HTTPError:
                raise BrokerUncertain("Could not reach Capital.com.")
            if r.status_code == 401 and attempt == 0:
                continue  # session ended: sign in again once (never repeats an order: 401 means not accepted)
            return r
        return r

    def _get(self, path: str, **kw):
        r = self._req("GET", path, **kw)
        if r.status_code == 401:
            raise BrokerError("Capital.com ended the session and refused a new one.")
        if r.status_code >= 400:
            raise BrokerError(f"Capital.com error: {_err(r)}")
        return r.json()

    def market(self, instrument: str) -> dict:
        if instrument not in self._spec:
            self._spec[instrument] = self._get(f"/markets/{epic_for(instrument)}")
        return self._spec[instrument]

    def _lot(self, instrument: str) -> float:
        return _num((self.market(instrument).get("instrument") or {}).get("lotSize")) or 1.0

    def _digits(self, instrument: str) -> int:
        d = _num((self.market(instrument).get("snapshot") or {}).get("decimalPlacesFactor"))
        return int(d) if d is not None else (3 if instrument.endswith("JPY") else 5)

    def instrument_specs(self, instruments: list[str]) -> dict:
        """Real contract details from Capital.com. Sizes there are in lots of `lotSize` units."""
        out: dict = {}
        known = [i for i in instruments if i in CATALOGUE]
        offered: dict[str, dict] = {}
        for k in range(0, len(known), 50):
            chunk = known[k:k + 50]
            try:
                rows = self._get("/markets", params={"epics": ",".join(epic_for(i) for i in chunk)}).get("markets", [])
            except BrokerError:
                rows = []
            for m in rows:
                inst = instrument_for(str(m.get("epic") or ""))
                if inst:
                    offered[inst] = m
        for inst in known:
            if inst not in offered:
                out[inst] = {"available": False, "broker_symbol": epic_for(inst), "source": "Capital.com"}
                continue
            try:
                m = self.market(inst)
            except BrokerError:
                out[inst] = {"available": False, "broker_symbol": epic_for(inst), "source": "Capital.com"}
                continue
            time.sleep(0.12)  # Capital.com allows 10 requests a second
            rules, ins = m.get("dealingRules") or {}, m.get("instrument") or {}
            lot = _num(ins.get("lotSize")) or 1.0
            mn, step, mx = _num(rules.get("minDealSize")), _num(rules.get("minSizeIncrement")), _num(rules.get("maxDealSize"))
            mf = _num(ins.get("marginFactor"))
            status = str((m.get("snapshot") or {}).get("marketStatus") or offered[inst].get("marketStatus") or "")
            out[inst] = {"available": True, "broker_symbol": epic_for(inst), "contract_size": lot,
                         # the platform counts whole units, so sizes below one unit are rounded up to one
                         "min_units": max((mn or 1) * lot, 1.0), "unit_step": max((step or mn or 1) * lot, 1.0),
                         "max_units": mx * lot if mx else None,
                         "margin_rate": mf / 100 if mf and str(ins.get("marginFactorUnit", "PERCENTAGE")) == "PERCENTAGE" else None,
                         "digits": self._digits(inst), "market_status": status, "source": "Capital.com"}
        return out

    # ---------- account ----------
    def _account(self) -> dict:
        accts = self._get("/accounts").get("accounts", [])
        for a in accts:
            if str(a.get("accountId")) == str(self.account_id):
                return a
        pref = [a for a in accts if a.get("preferred")] or accts
        if not pref:
            raise BrokerError("Capital.com returned no accounts.")
        return pref[0]

    def summary(self) -> AccountSummary:
        a = self._account()
        b = a.get("balance") or {}
        positions = self._positions()
        balance, upl = float(b.get("balance") or 0), float(b.get("profitLoss") or 0)
        return AccountSummary(str(a.get("currency") or ""), balance, balance + upl, upl,
                              float(b.get("deposit") or 0), float(b.get("available") or 0), len(positions))

    def _positions(self) -> list[dict]:
        return self._get("/positions").get("positions", [])

    def _as_trade(self, row: dict) -> dict:
        p, m = row.get("position") or {}, row.get("market") or {}
        inst = instrument_for(str(m.get("epic") or "")) or str(m.get("epic") or "")
        lot = _num(m.get("lotSize")) or 1.0
        sign = 1 if p.get("direction") == "BUY" else -1
        units = float(p.get("size") or 0) * lot
        return {"id": str(p.get("dealId")), "instrument": inst, "currentUnits": str(int(round(units)) * sign),
                "units_exact": units * sign, "price": p.get("level"),
                "openTime": (p.get("createdDateUTC") or p.get("createdDate") or "") + ("" if str(p.get("createdDateUTC", "")).endswith("Z") else "Z"),
                "clientExtensions": {"id": "", "comment": ""},
                "stopLossOrder": {"price": p["stopLevel"]} if p.get("stopLevel") else None,
                "takeProfitOrder": {"price": p["profitLevel"]} if p.get("profitLevel") else None}

    def open_trades(self) -> list[dict]:
        return [self._as_trade(r) for r in self._positions()]

    def _unrecorded(self, instrument: str, direction: int, since: datetime | None) -> dict | None:
        """An open position on this market and direction that the platform hasn't recorded, opened at or after
        `since`. Used instead of a client order id, which Capital.com doesn't have."""
        known = {str(x) for x in self.db.scalars(select(Position.broker_trade_id).where(Position.broker == self.name))}
        epic = epic_for(instrument)
        for row in self._positions():
            p, m = row.get("position") or {}, row.get("market") or {}
            if m.get("epic") != epic or str(p.get("dealId")) in known:
                continue
            if (p.get("direction") == "BUY") != (direction == 1):
                continue
            opened = _utc(p.get("createdDateUTC"))
            if since and opened and opened < since:
                continue
            return row
        return None

    # ---------- orders ----------
    def size_for(self, instrument: str, units: int) -> float:
        """Units -> Capital.com size, rounded DOWN to the step. 0 if below the market's minimum."""
        rules = self.market(instrument).get("dealingRules") or {}
        lot = self._lot(instrument)
        mn = _num(rules.get("minDealSize")) or 0.0
        step = _num(rules.get("minSizeIncrement")) or mn or 1.0
        size = floor(units / lot / step + 1e-9) * step
        mx = _num(rules.get("maxDealSize"))
        if mx:
            size = min(size, mx)
        return round(size, 8) if size >= mn - 1e-12 and size > 0 else 0.0

    def _record_open(self, row: dict, client_order_id: str, meta: dict, instrument: str, risk_usd: float,
                     quote: dict | None, plan_stop: float, plan_target: float | None) -> Position:
        p, m = row.get("position") or {}, row.get("market") or {}
        lot = _num(m.get("lotSize")) or self._lot(instrument)
        units = int(round(float(p.get("size") or 0) * lot))
        opened = _utc(p.get("createdDateUTC")) or datetime.now(timezone.utc)
        pos = Position(client_order_id=client_order_id, simulated=False, broker=self.name, broker_trade_id=str(p["dealId"]),
                       strategy=meta["strategy"], version=meta["version"], instrument=instrument,
                       direction=1 if p.get("direction") == "BUY" else -1, units=units,
                       entry_price=float(p["level"]), stop=float(p.get("stopLevel") or plan_stop),
                       target=float(p["profitLevel"]) if p.get("profitLevel") else plan_target,
                       risk_usd=round(risk_usd, 2), max_hours=meta.get("max_hours"),
                       entry_spread=(quote["ask"] - quote["bid"]) if quote else 0.0, reason=meta.get("reason", ""),
                       status="open", opened_at=opened, checked_until=datetime.now(timezone.utc), cost_usd=0)
        self.db.add(pos)
        self.db.commit()
        return pos

    @staticmethod
    def _signal_time(client_order_id: str) -> datetime | None:
        m = CLIENT_TS_RE.search(client_order_id)
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc) if m else None

    def open(self, *, client_order_id, instrument, direction, units, stop, target, quote, meta, now):
        self._check_live()
        local = self.db.scalar(select(Position).where(Position.client_order_id == client_order_id))
        if local:
            return local
        from app.risk.engine import usd
        since = self._signal_time(client_order_id) or (now - timedelta(minutes=10))
        per_unit = abs((quote["ask"] if direction == 1 else quote["bid"]) - stop)
        existing = self._unrecorded(instrument, direction, since)
        if existing:  # sent before a crash or a lost answer: record it, never send twice
            sent = float((existing.get("position") or {}).get("size") or 0) * self._lot(instrument)
            return self._record_open(existing, client_order_id, meta, instrument, sent * usd(instrument, per_unit, stop),
                                     quote, stop, target)
        size = self.size_for(instrument, units)
        if size <= 0:
            raise BrokerRejected(f"{units} units is below Capital.com's smallest trade size for this market, so no order "
                                 "was sent. A bigger account or a higher risk per trade is needed.")
        sent_units = size * self._lot(instrument)
        risk_usd = sent_units * usd(instrument, per_unit, stop)
        self._guard(instrument, int(round(sent_units)), risk_usd)
        digits = self._digits(instrument)
        body = {"epic": epic_for(instrument), "direction": "BUY" if direction == 1 else "SELL", "size": size,
                "guaranteedStop": False, "stopLevel": round(stop, digits)}
        if target is not None:
            body["profitLevel"] = round(target, digits)
        sent_at = since  # anything unrecorded on this market and side since the signal's candle is this order
        try:
            r = self._req("POST", "/positions", json=body)
        except BrokerUncertain:
            return self._after_doubt(client_order_id, meta, instrument, direction, risk_usd, quote, stop, target,
                                     sent_at, "Order result unknown (no answer from Capital.com).")
        if r.status_code >= 500:
            return self._after_doubt(client_order_id, meta, instrument, direction, risk_usd, quote, stop, target,
                                     sent_at, f"Capital.com server error {r.status_code}.")
        if r.status_code >= 400:
            raise BrokerRejected(f"Capital.com rejected the order: {_err(r)}")
        ref = str((r.json() or {}).get("dealReference") or "")
        try:
            conf = self._get(f"/confirms/{ref}") if ref else {}
        except BrokerError:
            conf = {}
        status = str(conf.get("dealStatus") or "")
        if status == "REJECTED":
            raise BrokerRejected(f"Capital.com rejected the order: {conf.get('reason') or conf.get('rejectReason') or 'no reason given'}")
        deal_id = next((str(a.get("dealId")) for a in conf.get("affectedDeals") or [] if a.get("dealId")), None) or conf.get("dealId")
        row = None
        if deal_id:
            r2 = self._req("GET", f"/positions/{deal_id}")
            row = r2.json() if r2.status_code == 200 else None
        row = row or self._unrecorded(instrument, direction, sent_at)
        if not row:
            raise BrokerUncertain("Capital.com took the order but the position isn't visible yet. Reconciliation will check again.")
        return self._record_open(row, client_order_id, meta, instrument, risk_usd, quote, stop, target)

    def _after_doubt(self, client_order_id, meta, instrument, direction, risk_usd, quote, stop, target, since, why):
        try:
            row = self._unrecorded(instrument, direction, since)
        except BrokerError:
            row = None
        if row:
            return self._record_open(row, client_order_id, meta, instrument, risk_usd, quote, stop, target)
        raise BrokerUncertain(f"{why} No position found yet. Reconciliation will check again.")

    # ---------- limit orders (Capital.com "working orders") ----------
    def _working(self) -> list[dict]:
        return self._get("/workingorders").get("workingOrders", [])

    def _find_working(self, po) -> dict | None:
        epic, side = epic_for(po.instrument), "BUY" if int(po.direction) == 1 else "SELL"
        for w in self._working():
            d = w.get("workingOrderData") or {}
            if po.broker_order_id and str(d.get("dealId")) == str(po.broker_order_id):
                return d
            if not po.broker_order_id and d.get("epic") == epic and d.get("direction") == side and \
                    abs((_num(d.get("orderLevel")) or 0) - float(po.entry)) < 1e-9 * max(1.0, float(po.entry)) + 1e-12:
                return d
        return None

    def place_limit(self, po) -> None:
        self._check_live()
        size = self.size_for(po.instrument, int(float(po.units)))
        if size <= 0:
            raise BrokerRejected(f"{int(float(po.units))} units is below Capital.com's smallest size for this market.")
        self._guard(po.instrument, int(float(po.units)), float(po.risk_usd))
        digits = self._digits(po.instrument)
        body = {"epic": epic_for(po.instrument), "direction": "BUY" if int(po.direction) == 1 else "SELL", "size": size,
                "level": round(float(po.entry), digits), "type": "LIMIT", "guaranteedStop": False,
                "goodTillDate": po.expires_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                "stopLevel": round(float(po.stop), digits)}
        if po.target is not None:
            body["profitLevel"] = round(float(po.target), digits)
        try:
            r = self._req("POST", "/workingorders", json=body)
        except BrokerUncertain:
            w = self._find_working(po)
            if w:
                po.broker_order_id = str(w.get("dealId"))
                self.db.commit()
                return
            raise
        if r.status_code >= 500:
            raise BrokerUncertain(f"Capital.com server error {r.status_code} on the limit order.")
        if r.status_code >= 400:
            raise BrokerRejected(f"Capital.com rejected the limit order: {_err(r)}")
        ref = str((r.json() or {}).get("dealReference") or "")
        try:
            conf = self._get(f"/confirms/{ref}") if ref else {}
        except BrokerError:
            conf = {}
        if str(conf.get("dealStatus") or "") == "REJECTED":
            raise BrokerRejected(f"Capital.com rejected the limit order: {conf.get('reason') or 'no reason given'}")
        deal = next((str(a.get("dealId")) for a in conf.get("affectedDeals") or [] if a.get("dealId")), None) or conf.get("dealId")
        if not deal:
            w = self._find_working(po)
            deal = w.get("dealId") if w else None
        if not deal:
            raise BrokerUncertain("Capital.com took the limit order but it isn't visible yet.")
        po.broker_order_id = str(deal)
        self.db.commit()

    def limit_state(self, po, now, bars=None, quote=None) -> str:
        local = self.db.scalar(select(Position).where(Position.client_order_id == po.client_order_id))
        if local is not None:
            po.position_id = local.id
            return "filled"
        if self._find_working(po):
            return "pending"
        row = self._unrecorded(po.instrument, int(po.direction), po.placed_at)
        if row:  # the working order is gone and a new position on this market and side appeared: it filled
            from app.risk.engine import usd
            p = row.get("position") or {}
            units = float(p.get("size") or 0) * self._lot(po.instrument)
            risk = units * usd(po.instrument, abs(float(p["level"]) - float(po.stop)), float(po.stop))
            pos = self._record_open(row, po.client_order_id, limit_meta(po), po.instrument, risk, None, float(po.stop),
                                    None if po.target is None else float(po.target))
            po.position_id = pos.id
            self.db.commit()
            return "filled"
        return "gone"

    def cancel_limit(self, po) -> None:
        if not po.broker_order_id:
            w = self._find_working(po)
            if not w:
                return
            po.broker_order_id = str(w.get("dealId"))
        r = self._req("DELETE", f"/workingorders/{po.broker_order_id}")
        if r.status_code < 400 or r.status_code == 404:
            return
        raise BrokerError(f"Capital.com could not cancel the limit order: {_err(r)}")

    def close(self, pos: Position, price: float | None, reason: str, now: datetime) -> Position:
        if pos.status != "open":
            return pos
        r = self._req("DELETE", f"/positions/{pos.broker_trade_id}")
        if r.status_code == 404:
            return self.sync_closed(pos)  # already closed at Capital.com (stop or target hit)
        if r.status_code >= 400:
            raise BrokerError(f"Capital.com could not close the trade: {_err(r)}")
        ref = str((r.json() or {}).get("dealReference") or "")
        if ref:
            try:
                conf = self._get(f"/confirms/{ref}")
                if conf.get("dealStatus") == "REJECTED":
                    raise BrokerError(f"Capital.com did not close the trade: {conf.get('reason') or 'no reason given'}")
            except BrokerUncertain:
                pass
        return self.sync_closed(pos, reason)

    def move_stop(self, pos: Position, new_stop: float) -> None:
        digits = self._digits(pos.instrument)
        body = {"guaranteedStop": False, "stopLevel": round(new_stop, digits)}
        if pos.target is not None:
            body["profitLevel"] = round(float(pos.target), digits)  # keep the target
        r = self._req("PUT", f"/positions/{pos.broker_trade_id}", json=body)
        if r.status_code >= 400:
            raise BrokerError(f"Capital.com could not move the stop: {_err(r)}")
        pos.stop = round(new_stop, digits)
        self.db.commit()

    def close_part(self, pos: Position, units: int, price: float, now: datetime) -> float:
        return 0.0  # Capital.com's API closes whole positions only: the trade is kept whole

    def sync_closed(self, pos: Position, reason: str | None = None) -> Position:
        """Record a position Capital.com has closed, from Capital.com's own history."""
        from app.risk.engine import usd
        opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
        frm = max(opened, datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        acts = self._get("/history/activity", params={"dealId": str(pos.broker_trade_id), "detailed": "true",
                                                      "from": frm}).get("activities", [])
        level, when = None, None
        for a in sorted(acts, key=lambda a: str(a.get("dateUTC") or a.get("date") or "")):
            d = a.get("details") or {}
            t = _utc(a.get("dateUTC"))
            lv = _num(d.get("level")) or _num(a.get("level"))
            if lv is None or str(a.get("status", "ACCEPTED")).upper() not in ("ACCEPTED", "EXECUTED", ""):
                continue
            if t and t <= opened + timedelta(seconds=2):
                continue  # the opening deal
            level, when = lv, t
        if level is None:
            raise BrokerError(f"Trade {pos.broker_trade_id} is not open at Capital.com but its close isn't in the history yet.")
        pnl = None
        try:
            txs = self._get("/history/transactions", params={"from": frm}).get("transactions", [])
            hits = [t for t in txs if str(pos.broker_trade_id) in (str(t.get("reference") or "") + str(t.get("note") or ""))]
            if hits:
                pnl = sum(float(t.get("size") or 0) for t in hits)
        except BrokerError:
            pnl = None
        if pnl is None:  # fall back to the price move (the account's report has the exact figure)
            pnl = usd(pos.instrument, (level - float(pos.entry_price)) * pos.direction * pos.units, level)
        self._record_close(pos, level, pnl, reason or self.close_reason(pos, level), when or datetime.now(timezone.utc), 0.0)
        return pos


    # ---------- prices (used for instruments the platform's own data account doesn't price) ----------
    page_size = 1000

    def get_quotes(self, instruments: list[str]) -> list[Quote]:
        out = []
        known = [i for i in instruments if i in CATALOGUE]
        for k in range(0, len(known), 50):
            rows = self._get("/markets", params={"epics": ",".join(epic_for(i) for i in known[k:k + 50])}).get("markets", [])
            for m in rows:
                inst = instrument_for(str(m.get("epic") or ""))
                bid, ask = _num(m.get("bid")), _num(m.get("offer"))
                if not inst or bid is None or ask is None:
                    continue
                out.append(Quote(inst, _utc(m.get("updateTimeUTC")) or datetime.now(timezone.utc), bid, ask,
                                 str(m.get("marketStatus") or "") == "TRADEABLE"))
        return out

    def _bars(self, rows: list[dict], granularity: str) -> list[Bar]:
        step, now, bars = TIMEFRAMES[granularity], datetime.now(timezone.utc), []
        for p in rows:
            t = _utc(p.get("snapshotTimeUTC"))
            o, h, lo, c = (p.get(k) or {} for k in ("openPrice", "highPrice", "lowPrice", "closePrice"))
            mids = [((_num(x.get("bid")) or 0) + (_num(x.get("ask")) or 0)) / 2 for x in (o, h, lo, c)]
            if t is None or not all(mids):
                continue
            spread = (_num(o.get("ask")) or 0) - (_num(o.get("bid")) or 0)
            bars.append(Bar(t, mids[0], mids[1], mids[2], mids[3], int(p.get("lastTradedVolume") or 0),
                            t + step <= now, spread if spread >= 0 else None))
        return sorted(bars, key=lambda b: b.time)

    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Bar]:
        r = self._get(f"/prices/{epic_for(instrument)}", params={"resolution": RESOLUTIONS[granularity],
                                                                  "max": min(max(count, 1), 1000)})
        return self._bars(r.get("prices", []), granularity)[-count:]

    def get_candles_page(self, instrument: str, granularity: str, start: datetime, count: int = 1000,
                         include_first: bool = True) -> list[Bar]:
        """History from `start` forwards. Empty stretches (before the broker's history begins) are skipped."""
        step, now = TIMEFRAMES[granularity], datetime.now(timezone.utc)
        frm = start
        while frm < now:
            to = min(frm + step * min(count, 1000), now)
            r = self._get(f"/prices/{epic_for(instrument)}", params={
                "resolution": RESOLUTIONS[granularity], "max": 1000,
                "from": frm.strftime("%Y-%m-%dT%H:%M:%S"), "to": to.strftime("%Y-%m-%dT%H:%M:%S")})
            bars = [b for b in self._bars(r.get("prices", []), granularity)
                    if b.time > start or (include_first and b.time == start)]
            if bars:
                return bars
            frm = to
        return []

    def test_connection(self) -> dict:
        return {"ok": True, "account": self.summary().currency}
