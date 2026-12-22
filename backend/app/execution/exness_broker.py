"""Exness accounts through the OFFICIAL Exness Trader API (exness-api.com, contract "Exness Trader API 1.0.2").

Built from Exness's public OpenAPI contract (trading.public.yaml 1.0.2). NOT yet tested against a real Exness
account: the build workspace has no key. Only verified "Exness trading accounts" can create API keys; standard
MetaTrader accounts can't use this API (use MetaTrader via MetaApi for those).

How it works (same safety rules as the other adapters):
- Every request is signed with the user's Ed25519 key: headers EXN-API-KEY, EXN-IDEMPOTENCY-KEY, EXN-TIMESTAMP,
  EXN-SIGN-VERSION=1, EXN-DATA (base64url JSON of api_key, idempotency_key, timestamp, sign_version, method, path
  with query, body_hash = base64url SHA-256 of the exact body bytes) and EXN-SIGN (Ed25519 over the decoded EXN-DATA).
- The account's own server ("access point") is found once through the gateway the user gives
  (GET /v1/trading/access-point?account_id=...). Only https addresses on exness.com are accepted, so a signed request
  can never be sent somewhere else.
- Orders are asynchronous: Exness answers "accepted" with an operation id, and we read the operation status until it
  is confirmed, rejected or failed.
- Our client order id is sent as EXN-IDEMPOTENCY-KEY, so sending the same order twice can't open two positions.
  Positions have no comment field, so before sending (and after any doubt) we also look for an open position on the
  same instrument and side that this platform hasn't recorded and that was opened after the signal: it is ours.
- A position is recorded only from Exness's own snapshot (open price, volume); stop and target go with the order, so
  Exness holds them (as an "sltp" order linked to the position) even if this app is offline.
- Volume is in lots: units = lots x contract_size. Lots are rounded DOWN to volume_step from volume_min.
- Exness does not tell through this API whether an account is demo or real money; the user says which when connecting.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from urllib.parse import urlencode, urlparse

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import PendingOrder, Position
from app.execution.broker import limit_meta
from app.execution.oanda_broker import AccountSummary, BrokerError, BrokerRejected, BrokerUncertain, RealBroker
from app.market_data.base import Bar, Quote
from app.market_data.instruments import CATALOGUE, TIMEFRAMES

DEFAULT_GATEWAY = "https://api.exness.com"
IDEM_RE = re.compile(r"^[A-Za-z0-9._~-]{5,128}$")
CLIENT_TS_RE = re.compile(r"-(\d{9,11})$")
OP_WAIT_S = 10.0
OP_POLL_S = 0.5


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def load_key(value: str) -> Ed25519PrivateKey:
    """Exness gives a 128-character hex key (private + public) or an unencrypted PKCS#8 PEM."""
    value = (value or "").strip()
    try:
        if re.fullmatch(r"[0-9a-fA-F]{128}", value):
            raw = bytes.fromhex(value)
            key = Ed25519PrivateKey.from_private_bytes(raw[:32])
            if key.public_key().public_bytes_raw() != raw[32:]:
                raise ValueError("mismatched key")
            return key
        loaded = serialization.load_pem_private_key(value.encode(), password=None)
        if isinstance(loaded, Ed25519PrivateKey):
            return loaded
    except (ValueError, TypeError):
        pass
    raise BrokerError("That isn't a valid Exness private key (a 128-character hex key or an Ed25519 PEM).")


def safe_origin(url: str) -> str:
    """Only https origins on exness.com, so a signed request can't go anywhere else."""
    u = urlparse((url or "").strip())
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not (host == "exness.com" or host.endswith(".exness.com")) or u.path not in ("", "/") \
            or u.query or u.username or u.port not in (None, 443):
        raise BrokerError("The Exness address must be an https address on exness.com (for example https://api.exness.com).")
    return f"https://{host}"


def idem_key(client_order_id: str) -> str:
    k = re.sub(r"[^A-Za-z0-9._~-]", "-", client_order_id)[:128]
    return k if IDEM_RE.match(k) else ("fxai-" + hashlib.sha256(client_order_id.encode()).hexdigest()[:40])


def symbol_candidates(instrument: str) -> list[str]:
    return [instrument.replace("_", "")]


def _num(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _utc(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


SPEC_TTL = 6 * 3600     # server address, instrument names and contract details
DETAILS_TTL = 300       # account settings
QUOTE_TTL = 10          # live price for instruments Exness supplies (gold, silver ...)
RATE_PAUSE = 60         # after Exness says "too many requests"
TAIL = 30               # newest candles re-read each time once the older history is held
_SHARED: dict = {}


def _shared(api_key: str, account_id: str, env: str) -> dict:
    """One store per Exness account for this server process, so the many short-lived connections (each page
    load, each bot check) don't all ask Exness the same things again."""
    k = hashlib.sha256(f"{env}|{api_key}|{account_id}".encode()).hexdigest()
    if k not in _SHARED:
        _SHARED[k] = {"host": None, "host_at": 0.0, "symbols": None, "symbols_at": 0.0, "cond": {}, "details": None,
                      "details_at": 0.0, "quotes": {}, "pause_until": 0.0, "candles": {}}
    return _SHARED[k]


class ExnessBroker(RealBroker):
    title = "Exness"

    def __init__(self, db: Session, creds: dict, account_id: str, environment: str = "practice",
                 transport: httpx.BaseTransport | None = None, timeout: float = 15.0, allow_live: bool = False,
                 sleep=time.sleep):
        if environment not in ("practice", "live") or (environment == "live" and not allow_live):
            raise BrokerError("Only demo accounts are allowed here.")
        if not creds.get("api_key") or not creds.get("private_key"):
            raise BrokerError("Exness API key details are missing. Connect the account again.")
        if not re.fullmatch(r"[0-9]{1,20}", str(account_id or "")):
            raise BrokerError("The Exness account number must be digits only.")
        self.live = environment == "live"
        self.name = "exness_live" if self.live else "exness_practice"
        self.db, self.account_id, self.environment = db, str(account_id), environment
        self._api_key = str(creds["api_key"]).strip()
        if not self._api_key or any(ord(c) < 33 or ord(c) > 126 for c in self._api_key):
            raise BrokerError("The Exness API key id looks wrong. Copy it again from Key Management.")
        self._key = load_key(creds["private_key"])
        self._gateway = safe_origin(creds.get("gateway") or DEFAULT_GATEWAY)
        self._host: str | None = creds.get("access_point") and safe_origin(creds["access_point"])
        self._c = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False, trust_env=False)
        self._sleep = sleep
        sh = _shared(self._api_key, self.account_id, self.environment)
        self._sh = sh
        self._cond: dict[str, dict] = sh["cond"]
        self._symbols: dict[str, str] | None = sh["symbols"] if sh["symbols_at"] > time.monotonic() - SPEC_TTL else None
        if not self._host and sh["host"] and sh["host_at"] > time.monotonic() - SPEC_TTL:
            self._host = sh["host"]

    # ---------- signing and transport ----------
    def _headers(self, method: str, path: str, body: bytes, idem: str) -> dict:
        ts = int(time.time() * 1000)
        payload = json.dumps({"api_key": self._api_key, "idempotency_key": idem, "timestamp": ts, "sign_version": 1,
                              "method": method, "path": path, "body_hash": _b64(hashlib.sha256(body).digest())},
                             separators=(",", ":"), ensure_ascii=False).encode()
        h = {"EXN-API-KEY": self._api_key, "EXN-IDEMPOTENCY-KEY": idem, "EXN-TIMESTAMP": str(ts),
             "EXN-SIGN-VERSION": "1", "EXN-DATA": _b64(payload), "EXN-SIGN": _b64(self._key.sign(payload))}
        if body:
            h["Content-Type"] = "application/json"
        return h

    def _send(self, origin: str, method: str, path: str, params: dict | None = None, body: dict | None = None,
              idem: str = "") -> httpx.Response:
        if method != "GET" and not IDEM_RE.match(idem):
            raise BrokerError("Internal: an Exness order needs an idempotency key.")
        left = self._sh["pause_until"] - time.monotonic()
        if left > 0 and method == "GET":  # Exness asked us to slow down: don't make it worse (orders still go)
            raise BrokerUncertain(f"Exness asked us to slow down; trying again in {int(left) + 1} s.")
        full = path + (("?" + urlencode(params)) if params else "")
        raw = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        try:
            r = self._c.request(method, origin + full, content=raw or None, headers=self._headers(method, full, raw, idem))
        except httpx.TimeoutException:
            raise BrokerUncertain("Exness did not answer in time.")
        except httpx.HTTPError:
            raise BrokerUncertain("Could not reach Exness.")
        if r.status_code == 429 or (r.status_code >= 400 and "RATE_LIMIT" in self._err(r).upper()):
            self._sh["pause_until"] = time.monotonic() + RATE_PAUSE
            raise BrokerUncertain(f"Exness asked us to slow down (too many requests); pausing {RATE_PAUSE} s.")
        return r

    @staticmethod
    def _err(r: httpx.Response) -> str:
        try:
            j = r.json()
            return str(j.get("message") or j.get("error_message") or j.get("error") or j.get("code") or r.status_code)[:300]
        except ValueError:
            return f"HTTP {r.status_code}"

    def host(self, refresh: bool = False) -> str:
        """The account's own Exness server, found through the gateway (cached)."""
        if self._host and not refresh:
            return self._host
        r = self._send(self._gateway, "GET", "/v1/trading/access-point", {"account_id": self.account_id})
        if r.status_code in (401, 403):
            raise BrokerError(f"Exness refused the API key: {self._err(r)}")
        if r.status_code >= 400:
            raise BrokerError(f"Exness could not find this account's server: {self._err(r)}")
        j = r.json() or {}
        if j.get("account_id") not in (None, "", self.account_id):
            raise BrokerError("Exness answered for a different account.")
        self._host = safe_origin(str(j.get("access_point") or ""))
        self._sh["host"], self._sh["host_at"] = self._host, time.monotonic()
        return self._host

    def _get(self, path: str, params: dict | None = None) -> dict:
        r = self._send(self.host(), "GET", path, params)
        if r.status_code >= 400:
            raise BrokerError(f"Exness: {self._err(r)}")
        return r.json() or {}

    def _acct(self, kind: str) -> str:
        return f"/v1/{kind}/accounts/{self.account_id}"

    # ---------- account, instruments ----------
    def details(self) -> dict:
        """Account settings (currency, leverage, status): they rarely change, so asked at most every few minutes."""
        sh = self._sh
        if sh["details"] is None or sh["details_at"] < time.monotonic() - DETAILS_TTL:
            sh["details"], sh["details_at"] = self._get(self._acct("configuration") + "/account"), time.monotonic()
        return sh["details"]

    def snapshot(self) -> dict:
        return self._get(self._acct("trading") + "/snapshot")

    def summary(self) -> AccountSummary:
        d = self.details()
        s = self.snapshot()
        a = s.get("account_state") or {}
        bal, eq, used = float(a.get("balance") or 0), float(a.get("equity") or 0), float(a.get("used_margin") or 0)
        cur = str((d.get("settings") or {}).get("currency") or "")
        return AccountSummary(cur, bal, eq, eq - bal, used, eq - used, len(s.get("positions") or []))

    def symbol(self, instrument: str) -> str | None:
        """Exness name for a platform instrument (EUR_USD -> EURUSD, or EURUSDm etc. on some account types)."""
        if self._symbols is None:
            names = [str(x) for x in (self._get(self._acct("configuration") + "/instruments").get("instruments") or [])]
            out: dict[str, str] = {}
            for inst in CATALOGUE:
                base = inst.replace("_", "")
                exact = [n for n in names if n == base]
                suffixed = sorted(n for n in names if n.startswith(base) and len(n) - len(base) <= 2 and n[len(base):].isalpha())
                pick = (exact or suffixed or [None])[0]
                if pick:
                    out[inst] = pick
            self._symbols = out
            self._sh["symbols"], self._sh["symbols_at"] = out, time.monotonic()
        return self._symbols.get(instrument)

    def instrument_for(self, name: str) -> str | None:
        if self._symbols is None:
            try:
                self.symbol("EUR_USD")
            except BrokerError:
                return None
        return next((i for i, n in (self._symbols or {}).items() if n == name), None)

    def conditions(self, instrument: str) -> dict:
        if instrument not in self._cond:
            sym = self.symbol(instrument)
            if not sym:
                raise BrokerRejected(f"{instrument.replace('_', '/')} isn't available on this Exness account.")
            self._cond[instrument] = self._get(self._acct("configuration") + f"/instruments/{sym}/conditions")
        return self._cond[instrument]

    def _contract(self, instrument: str) -> float:
        return _num(self.conditions(instrument).get("contract_size")) or 100000.0

    def _digits(self, instrument: str) -> int:
        d = self.conditions(instrument).get("point_digits")
        return int(d) if d is not None else (3 if instrument.endswith("JPY") else 5)

    def _price(self, instrument: str, price: float) -> str:
        return f"{price:.{self._digits(instrument)}f}"

    def instrument_specs(self, instruments: list[str]) -> dict:
        out: dict = {}
        for inst in [i for i in instruments if i in CATALOGUE]:
            try:
                sym = self.symbol(inst)
                c = self.conditions(inst) if sym else None
            except BrokerError:
                sym, c = self._symbols.get(inst) if self._symbols else None, None
            if not c:
                out[inst] = {"available": False, "broker_symbol": sym or inst.replace("_", ""), "source": "Exness"}
                continue
            cs = _num(c.get("contract_size")) or 100000.0
            mn, step, mx = _num(c.get("volume_min")), _num(c.get("volume_step")), _num(c.get("volume_max"))
            mp = _num(c.get("margin_percent"))
            out[inst] = {"available": str(c.get("trade_mode") or "full") not in ("disabled",), "broker_symbol": sym,
                         "contract_size": cs, "min_units": max((mn or 0.01) * cs, 1.0), "unit_step": max((step or mn or 0.01) * cs, 1.0),
                         "max_units": mx * cs if mx else None, "margin_rate": mp / 100 if mp else None,
                         "digits": int(c["point_digits"]) if c.get("point_digits") is not None else None, "source": "Exness"}
        return out

    def lots_for(self, instrument: str, units: float) -> Decimal:
        """Units -> lots, rounded DOWN to the step from volume_min. 0 if below the minimum."""
        c = self.conditions(instrument)
        cs = Decimal(str(c.get("contract_size") or "100000"))
        mn = Decimal(str(c.get("volume_min") or "0.01"))
        step = Decimal(str(c.get("volume_step") or mn))
        lots = Decimal(str(units)) / cs
        if lots < mn:
            return Decimal(0)
        n = ((lots - mn) / step).to_integral_value(rounding=ROUND_DOWN)
        out = mn + n * step
        mx = c.get("volume_max")
        if mx is not None:
            out = min(out, Decimal(str(mx)))
        return out.normalize()

    # ---------- positions ----------
    def _sltp(self, snap: dict) -> dict[str, dict]:
        """position_id -> its active SLTP order (stop/target held at Exness)."""
        out = {}
        for o in snap.get("orders") or []:
            if o.get("order_type") == "sltp" and o.get("position_id") and o.get("state") in ("placed", "pending_new"):
                out[str(o["position_id"])] = o
        return out

    def _as_trade(self, p: dict, sltp: dict) -> dict:
        inst = self.instrument_for(str(p.get("instrument") or "")) or str(p.get("instrument") or "")
        sign = 1 if p.get("direction") == "buy" else -1
        cs = self._contract(inst) if inst in CATALOGUE else 100000.0
        units = float(p.get("volume") or 0) * cs
        o = sltp.get(str(p.get("position_id"))) or {}
        ct = str(p.get("create_time") or "")
        return {"id": str(p.get("position_id")), "instrument": inst, "currentUnits": str(int(round(units)) * sign),
                "price": p.get("open_price"), "openTime": ct if ct.endswith("Z") or "+" in ct else ct + "Z",
                "clientExtensions": {"id": "", "comment": ""},
                "stopLossOrder": {"price": o["stop_loss_price"]} if o.get("stop_loss_price") else None,
                "takeProfitOrder": {"price": o["take_profit_price"]} if o.get("take_profit_price") else None}

    def open_trades(self) -> list[dict]:
        s = self.snapshot()
        sltp = self._sltp(s)
        return [self._as_trade(p, sltp) for p in s.get("positions") or [] if p.get("state", "open") == "open"]

    def _unrecorded(self, instrument: str, direction: int, since: datetime | None) -> tuple[dict, dict] | None:
        known = {str(x) for x in self.db.scalars(select(Position.broker_trade_id).where(Position.broker == self.name))}
        sym = self.symbol(instrument)
        s = self.snapshot()
        for p in s.get("positions") or []:
            if p.get("instrument") != sym or str(p.get("position_id")) in known or p.get("state", "open") != "open":
                continue
            if (p.get("direction") == "buy") != (direction == 1):
                continue
            opened = _utc(p.get("create_time"))
            if since and opened and opened < since:
                continue
            return p, self._sltp(s)
        return None

    def _record_open(self, found: tuple[dict, dict], client_order_id: str, meta: dict, instrument: str, risk_usd: float,
                     quote: dict | None, plan_stop: float, plan_target: float | None) -> Position:
        p, sltp = found
        o = sltp.get(str(p["position_id"])) or {}
        units = int(round(float(p.get("volume") or 0) * self._contract(instrument)))
        pos = Position(client_order_id=client_order_id, simulated=False, broker=self.name, broker_trade_id=str(p["position_id"]),
                       strategy=meta["strategy"], version=meta["version"], instrument=instrument,
                       direction=1 if p.get("direction") == "buy" else -1, units=units,
                       entry_price=float(p.get("open_price")), stop=float(o.get("stop_loss_price") or plan_stop),
                       target=float(o["take_profit_price"]) if o.get("take_profit_price") else plan_target,
                       risk_usd=round(risk_usd, 2), max_hours=meta.get("max_hours"),
                       entry_spread=(quote["ask"] - quote["bid"]) if quote else 0.0, reason=meta.get("reason", ""),
                       status="open", opened_at=_utc(p.get("create_time")) or datetime.now(timezone.utc),
                       checked_until=datetime.now(timezone.utc), cost_usd=abs(float(p.get("commission") or 0)))
        self.db.add(pos)
        self.db.commit()
        if not o.get("stop_loss_price"):
            self._protect(pos, plan_stop)
        return pos

    def _protect(self, pos: Position, stop: float) -> None:
        """Every trade must have a stop held at Exness. If none is visible, look once more, then attach it; if that
        fails, close the position at once rather than leave it unprotected."""
        self._sleep(1.0)
        if self._sltp(self.snapshot()).get(str(pos.broker_trade_id), {}).get("stop_loss_price"):
            return
        try:
            self.move_stop(pos, stop)
            return
        except BrokerError as e:
            why = str(e)
        try:
            self.close(pos, None, "closed: stop-loss could not be attached", datetime.now(timezone.utc))
        except BrokerError:
            raise BrokerUncertain(f"Position {pos.broker_trade_id} has NO stop at Exness and could not be closed "
                                  f"({why}). Close it in Exness now.")
        raise BrokerRejected(f"Exness opened the trade without a stop-loss and it couldn't be attached ({why}), "
                             "so the trade was closed straight away.")

    def _wait(self, ack: dict) -> dict:
        """Read an operation's status until it is final (or the wait ends)."""
        op = str(ack.get("operation_id") or "")
        if not op:
            return {"status": "pending"}
        end = time.monotonic() + OP_WAIT_S
        last: dict = {"status": "pending"}
        while True:
            try:
                last = self._get(self._acct("trading") + f"/operations/{op}")
            except BrokerUncertain:
                pass
            if last.get("status") in ("confirmed", "rejected", "failed") or time.monotonic() >= end:
                return last
            self._sleep(OP_POLL_S)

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
        found = self._unrecorded(instrument, direction, since)
        if found:  # sent before a crash or a lost answer: record it, never send twice
            sent = float(found[0].get("volume") or 0) * self._contract(instrument)
            return self._record_open(found, client_order_id, meta, instrument, sent * usd(instrument, per_unit, stop),
                                     quote, stop, target)
        lots = self.lots_for(instrument, units)
        if lots <= 0:
            raise BrokerRejected(f"{units} units is below Exness's smallest trade size for this instrument, so no order "
                                 "was sent. A bigger account or a higher risk per trade is needed.")
        sent_units = float(lots) * self._contract(instrument)
        risk_usd = sent_units * usd(instrument, per_unit, stop)
        self._guard(instrument, int(round(sent_units)), risk_usd)
        body = {"instrument": self.symbol(instrument), "side": "buy" if direction == 1 else "sell", "volume": str(lots),
                "stop_loss_price": self._price(instrument, stop), "comment": idem_key(client_order_id)[:31]}
        if target is not None:
            body["take_profit_price"] = self._price(instrument, target)
        try:
            r = self._send(self.host(), "POST", self._acct("trading") + "/positions", body=body, idem=idem_key(client_order_id))
        except BrokerUncertain:
            return self._after_doubt(client_order_id, meta, instrument, direction, risk_usd, quote, stop, target, since,
                                     "Order result unknown (no answer from Exness).")
        if r.status_code >= 500:
            return self._after_doubt(client_order_id, meta, instrument, direction, risk_usd, quote, stop, target, since,
                                     f"Exness server error {r.status_code}.")
        if r.status_code >= 400:
            raise BrokerRejected(f"Exness rejected the order: {self._err(r)}")
        st = self._wait(r.json() or {})
        if st.get("status") in ("rejected", "failed"):
            raise BrokerRejected(f"Exness {st['status']} the order: {st.get('error_message') or st.get('error_code') or 'no reason given'}")
        found = self._unrecorded(instrument, direction, since)
        if not found:
            raise BrokerUncertain("Exness accepted the order but the position isn't visible yet. Reconciliation will check again.")
        return self._record_open(found, client_order_id, meta, instrument, risk_usd, quote, stop, target)

    def _after_doubt(self, client_order_id, meta, instrument, direction, risk_usd, quote, stop, target, since, why):
        try:
            found = self._unrecorded(instrument, direction, since)
        except BrokerError:
            found = None
        if found:
            return self._record_open(found, client_order_id, meta, instrument, risk_usd, quote, stop, target)
        raise BrokerUncertain(f"{why} No position found yet. Reconciliation will check again.")

    # ---------- limit orders ----------
    def _find_limit(self, po, snap: dict | None = None) -> dict | None:
        snap = snap or self.snapshot()
        sym, side = self.symbol(po.instrument), "buy" if int(po.direction) == 1 else "sell"
        mine = {str(x) for x in self.db.scalars(select(PendingOrder.broker_order_id).where(
            PendingOrder.broker == self.name, PendingOrder.id != po.id, PendingOrder.broker_order_id.is_not(None)))}
        for o in snap.get("orders") or []:
            if o.get("order_type") != "limit" or o.get("state") not in ("placed", "pending_new"):
                continue
            if po.broker_order_id and str(o.get("order_id")) == str(po.broker_order_id):
                return o
            if not po.broker_order_id and o.get("instrument") == sym and o.get("direction") == side and \
                    str(o.get("order_id")) not in mine and abs((_num(o.get("price")) or 0) - float(po.entry)) <= \
                    10 ** -self._digits(po.instrument) / 2:
                return o
        return None

    def place_limit(self, po) -> None:
        self._check_live()
        lots = self.lots_for(po.instrument, float(po.units))
        if lots <= 0:
            raise BrokerRejected(f"{int(float(po.units))} units is below Exness's smallest trade size for this instrument.")
        self._guard(po.instrument, int(float(po.units)), float(po.risk_usd))
        body = {"instrument": self.symbol(po.instrument), "side": "buy" if int(po.direction) == 1 else "sell", "type": "limit",
                "volume": str(lots), "price": self._price(po.instrument, float(po.entry)),
                "stop_loss_price": self._price(po.instrument, float(po.stop)), "comment": idem_key(po.client_order_id)[:31]}
        if po.target is not None:
            body["take_profit_price"] = self._price(po.instrument, float(po.target))
        try:
            r = self._send(self.host(), "POST", self._acct("trading") + "/orders", body=body, idem=idem_key(po.client_order_id))
        except BrokerUncertain:
            o = self._find_limit(po)
            if o:
                po.broker_order_id = str(o.get("order_id"))
                self.db.commit()
                return
            raise
        if r.status_code >= 500:
            raise BrokerUncertain(f"Exness server error {r.status_code} on the limit order.")
        if r.status_code >= 400:
            raise BrokerRejected(f"Exness rejected the limit order: {self._err(r)}")
        st = self._wait(r.json() or {})
        if st.get("status") in ("rejected", "failed"):
            raise BrokerRejected(f"Exness {st['status']} the limit order: {st.get('error_message') or st.get('error_code') or 'no reason given'}")
        o = self._find_limit(po)
        if not o:
            raise BrokerUncertain("Exness accepted the limit order but it isn't visible yet.")
        po.broker_order_id = str(o.get("order_id"))
        self.db.commit()

    def limit_state(self, po, now, bars=None, quote=None) -> str:
        local = self.db.scalar(select(Position).where(Position.client_order_id == po.client_order_id))
        if local is not None:
            po.position_id = local.id
            return "filled"
        if self._find_limit(po):
            return "pending"
        found = self._unrecorded(po.instrument, int(po.direction), po.placed_at)
        if found:  # the limit order is gone and a new position on this instrument and side appeared: it filled
            from app.risk.engine import usd
            units = float(found[0].get("volume") or 0) * self._contract(po.instrument)
            risk = units * usd(po.instrument, abs(float(found[0]["open_price"]) - float(po.stop)), float(po.stop))
            pos = self._record_open(found, po.client_order_id, limit_meta(po), po.instrument, risk, None, float(po.stop),
                                    None if po.target is None else float(po.target))
            po.position_id = pos.id
            self.db.commit()
            return "filled"
        return "gone"

    def cancel_limit(self, po) -> None:
        if not po.broker_order_id:
            o = self._find_limit(po)
            if not o:
                return
            po.broker_order_id = str(o.get("order_id"))
        r = self._send(self.host(), "DELETE", self._acct("trading") + f"/orders/{po.broker_order_id}",
                       idem=idem_key("c-" + po.client_order_id))
        if r.status_code == 404:
            return
        if r.status_code >= 400:
            raise BrokerError(f"Exness could not cancel the limit order: {self._err(r)}")
        st = self._wait(r.json() or {})
        if st.get("status") in ("rejected", "failed") and self._find_limit(po):
            raise BrokerError(f"Exness did not cancel the limit order: {st.get('error_message') or st.get('error_code') or 'no reason'}")

    def _delete(self, pos: Position, params: dict | None, idem: str) -> dict:
        r = self._send(self.host(), "DELETE", self._acct("trading") + f"/positions/{pos.broker_trade_id}", params=params, idem=idem)
        if r.status_code == 404:
            return {"status": "gone"}
        if r.status_code >= 400:
            raise BrokerError(f"Exness could not close the trade: {self._err(r)}")
        st = self._wait(r.json() or {})
        if st.get("status") in ("rejected", "failed"):
            raise BrokerError(f"Exness did not close the trade: {st.get('error_message') or st.get('error_code') or 'no reason given'}")
        return st

    def close(self, pos: Position, price: float | None, reason: str, now: datetime) -> Position:
        if pos.status != "open":
            return pos
        self._delete(pos, None, idem_key(f"fxai-close-{pos.id}"))
        return self.sync_closed(pos, reason)

    def close_part(self, pos: Position, units: int, price: float, now: datetime) -> float:
        lots = self.lots_for(pos.instrument, min(units, pos.units - 1))
        if lots <= 0:
            return 0.0
        before = datetime.now(timezone.utc) - timedelta(seconds=5)
        self._delete(pos, {"volume": str(lots)}, idem_key(f"fxai-part-{pos.id}-{int(time.time())}"))
        deals = self._deals(pos, before)
        pnl = sum(float(((d.get("profit") or {}).get("amount")) or 0) for d in deals if d.get("type") == "close")
        cut = int(round(float(lots) * self._contract(pos.instrument)))
        pos.units = max(int(pos.units) - cut, 1)
        pos.partial_pnl_usd = round(float(pos.partial_pnl_usd or 0) + pnl, 2)
        self.db.commit()
        return pnl

    def move_stop(self, pos: Position, new_stop: float) -> None:
        """Changes the stop on the position's SLTP order (keeps the target); creates one if Exness has none."""
        s = self.snapshot()
        o = self._sltp(s).get(str(pos.broker_trade_id))
        idem = idem_key(f"fxai-sl-{pos.id}-{int(time.time())}")
        sl = self._price(pos.instrument, new_stop)
        if o:
            r = self._send(self.host(), "PATCH", self._acct("trading") + f"/orders/{o['order_id']}",
                           body={"stop_loss_price": sl}, idem=idem)
        else:
            body = {"position_id": str(pos.broker_trade_id), "type": "sltp", "stop_loss_price": sl}
            if pos.target is not None:
                body["take_profit_price"] = self._price(pos.instrument, float(pos.target))
            r = self._send(self.host(), "POST", self._acct("trading") + "/orders", body=body, idem=idem)
        if r.status_code >= 400:
            raise BrokerError(f"Exness could not move the stop: {self._err(r)}")
        st = self._wait(r.json() or {})
        if st.get("status") != "confirmed":
            raise BrokerError(f"Exness did not confirm the stop change ({st.get('status')}): "
                              f"{st.get('error_message') or 'check the trade at Exness'}")
        pos.stop = float(sl)
        self.db.commit()

    def _deals(self, pos: Position, since: datetime) -> list[dict]:
        frm = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out, cursor, seen = [], None, set()
        for _ in range(10):
            params = {"cursor": cursor} if cursor else {"from": frm, "limit": 200}
            page = self._get(f"/v1/history/accounts/{self.account_id}/deals", params)
            for item in page.get("items") or []:
                d = item.get("deal") or {}
                if str(d.get("position_id")) == str(pos.broker_trade_id):
                    out.append(d)
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor or cursor in seen:
                break
            seen.add(cursor)
        return out

    def sync_closed(self, pos: Position, reason: str | None = None) -> Position:
        """Record a position Exness has closed, from Exness's own deal history (price, profit, commission)."""
        opened = pos.opened_at if pos.opened_at.tzinfo else pos.opened_at.replace(tzinfo=timezone.utc)
        deals = [d for d in self._deals(pos, opened - timedelta(minutes=1)) if d.get("type") == "close"]
        if not deals:
            raise BrokerError(f"Trade {pos.broker_trade_id} is not open at Exness but its close isn't in the history yet.")
        last = max(deals, key=lambda d: str(d.get("create_time") or ""))
        price = float(last.get("price") or 0)
        # every close deal of this position, partial closes included (so partial_pnl_usd is NOT added again)
        pnl = sum(float(((d.get("profit") or {}).get("amount")) or 0) for d in deals)
        commission = sum(abs(float(d.get("commission") or 0)) for d in deals)
        self._record_close(pos, price, pnl, reason or self.close_reason(pos, price),
                           _utc(last.get("create_time")) or datetime.now(timezone.utc), commission)
        return pos

    # ---------- prices (used for instruments the platform's own data account doesn't price, e.g. gold) ----------
    page_size = 1000
    TF = {"M1": "M1", "M5": "M5", "M15": "M15", "M30": "M30", "H1": "H1", "H4": "H4", "D": "D1", "W": "W1"}

    @staticmethod
    def _iso(t: datetime) -> str:
        return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _candles(self, instrument: str, timeframe: str, frm: datetime, count: int) -> list[dict]:
        sym = self.symbol(instrument)
        if not sym:
            raise BrokerError(f"Exness does not offer {instrument.replace('_', '/')} on this account.")
        return self._get(f"/v1/market-data/accounts/{self.account_id}/candles",
                         {"instrument": sym, "timeframe": timeframe, "price_type": "both",
                          "from": self._iso(frm), "count": count}).get("candles", [])

    def _bars(self, rows: list[dict], granularity: str) -> list[Bar]:
        step, now, out = TIMEFRAMES[granularity], datetime.now(timezone.utc), []
        for c in rows:
            t = _utc(c.get("time"))
            b, a = c.get("bid") or {}, c.get("ask") or {}
            vals = [(_num(b.get(k)), _num(a.get(k))) for k in ("open", "high", "low", "close")]
            if t is None or any(x is None or y is None for x, y in vals):
                continue
            o, h, lo, cl = ((x + y) / 2 for x, y in vals)  # mid prices, like the platform's own data
            spread = vals[0][1] - vals[0][0]
            out.append(Bar(t, o, h, lo, cl, int(c.get("volume") or 0), t + step <= now, spread if spread >= 0 else None))
        return sorted(out, key=lambda x: x.time)

    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Bar]:
        """The newest `count` candles. Exness gives at most 1,000 per request, so longer histories (SLP needs
        about 1,300 fifteen-minute candles) are read in pages going back in time - once. After that only the
        newest few candles are asked for and joined to the held history, so a bot checking every minute
        doesn't use up Exness's request limit."""
        want, now = max(count, 1), datetime.now(timezone.utc)
        key, step = (instrument, granularity), TIMEFRAMES[granularity]
        held = self._sh["candles"].get(key)  # {time string: row}
        if held:
            newest = max((_utc(t) for t in held), default=None)
            if len(held) >= want and newest and now - newest <= step * (TAIL - 2):
                tail = self._candles(instrument, self.TF[granularity], now, -TAIL)
                if tail:
                    for c in tail:
                        held[c.get("time")] = c  # newer copy of a still-forming candle wins
                    rows = sorted(held.values(), key=lambda c: _utc(c.get("time")) or now)[-max(want, 6000):]
                    self._sh["candles"][key] = {c.get("time"): c for c in rows}
                    return self._bars(rows, granularity)[-count:]
        frm, rows, seen = now, [], set()
        for _ in range(6):
            n = min(want - len(rows), self.page_size)
            if n <= 0:
                break
            chunk = [c for c in self._candles(instrument, self.TF[granularity], frm, -n) if c.get("time") not in seen]
            if not chunk:
                break
            seen.update(c.get("time") for c in chunk)
            rows = chunk + rows
            oldest = min((_utc(c.get("time")) for c in chunk if _utc(c.get("time"))), default=None)
            if oldest is None or len(chunk) < n:
                break
            frm = oldest
        if rows:
            self._sh["candles"][key] = {c.get("time"): c for c in rows}
        return self._bars(rows, granularity)[-count:]

    def get_candles_page(self, instrument: str, granularity: str, start: datetime, count: int = 1000,
                         include_first: bool = True) -> list[Bar]:
        rows = self._candles(instrument, self.TF[granularity], start, min(max(count, 1), self.page_size))
        return [b for b in self._bars(rows, granularity) if b.time > start or (include_first and b.time == start)]

    def get_quotes(self, instruments: list[str]) -> list[Quote]:
        """Live bid/ask from the newest 5-second candle (Exness gives live ticks only over a websocket)."""
        out, now = [], datetime.now(timezone.utc)
        qc = self._sh["quotes"]
        for inst in [i for i in instruments if i in CATALOGUE]:
            hit = qc.get(inst)
            if hit and hit[0] > time.monotonic() - QUOTE_TTL:
                out.append(hit[1])
                continue
            try:
                rows = self._candles(inst, "S5", now, -1)
            except BrokerError:
                if hit and hit[0] > time.monotonic() - 120:  # brief hiccup or slow-down: keep the last price
                    out.append(hit[1])
                continue
            if not rows:
                continue
            c = rows[-1]
            bid, ask, t = _num((c.get("bid") or {}).get("close")), _num((c.get("ask") or {}).get("close")), _utc(c.get("time"))
            if bid is None or ask is None or t is None:
                continue
            # no candle for minutes = market closed or paused: the quote is kept but marked not tradeable
            q = Quote(inst, t + timedelta(seconds=5), bid, ask, now - t < timedelta(minutes=3))
            qc[inst] = (time.monotonic(), q)
            out.append(q)
        return out

    def test_connection(self) -> dict:
        return {"ok": True, "account": self.summary().currency}
