"""Exness (official Exness Trader API 1.0.2), tested against a fake Exness built from its public OpenAPI contract.
The fake checks every request's Ed25519 signature with the real public key, the EXN-DATA fields, the body hash and the
idempotency header. NOT a test against real Exness (no key in the build workspace)."""
import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app.brokers import service as svc
from app.db.models import BrokerAccount, Position
from app.execution import exness_broker as eb
from app.execution.oanda_broker import BrokerError, BrokerUncertain, BrokerRejected
from tests.test_trading import NOW, db  # noqa: F401

PRIV = Ed25519PrivateKey.generate()
HEX = (PRIV.private_bytes_raw() + PRIV.public_key().public_bytes_raw()).hex()
API_KEY, ACCOUNT = "exnsk-demo-test-1", "12345678"
QUOTE = {"bid": 1.10000, "ask": 1.10010, "stale": False, "tradeable": True}
META = {"strategy": "always", "version": "1.0", "reason": "test", "max_hours": 24}


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeExness:
    def __init__(self):
        self.positions: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.ops: dict[str, dict] = {}
        self.deals: list[dict] = []
        self.idem_seen: dict[str, str] = {}
        self.sent, self.mode, self.next = [], "fill", 100
        self.no_sltp = False
        self.extra = None  # optional handler for routes a test adds (e.g. market data)

    def _id(self):
        self.next += 1
        return str(self.next)

    def _ack(self, status="confirmed", err=None):
        op = self._id()
        self.ops[op] = {"operation_id": op, "status": status, "created_at": "x", "updated_at": "x",
                        **({"error_code": "NO_MONEY", "error_message": err} if err else {})}
        return httpx.Response(202, json={"operation_id": op, "status": "accepted"})

    def handle(self, req: httpx.Request):
        h = req.headers
        data = json.loads(unb64(h["EXN-DATA"]))
        PRIV.public_key().verify(unb64(h["EXN-SIGN"]), unb64(h["EXN-DATA"]))  # raises if the signature is wrong
        full = req.url.raw_path.decode()
        assert data == {"api_key": API_KEY, "idempotency_key": h["EXN-IDEMPOTENCY-KEY"], "timestamp": int(h["EXN-TIMESTAMP"]),
                        "sign_version": 1, "method": req.method, "path": full,
                        "body_hash": base64.urlsafe_b64encode(hashlib.sha256(req.content).digest()).rstrip(b"=").decode()}
        assert h["EXN-SIGN-VERSION"] == "1" and h["EXN-API-KEY"] == API_KEY
        if req.method == "GET":
            assert h["EXN-IDEMPOTENCY-KEY"] == ""
        else:
            assert 5 <= len(h["EXN-IDEMPOTENCY-KEY"]) <= 128
        p = req.url.path
        if req.url.host == "api.exness.com":
            assert p == "/v1/trading/access-point" and req.url.params["account_id"] == ACCOUNT
            return httpx.Response(200, json={"access_point": "https://ap-test.exness.com", "account_id": ACCOUNT})
        assert req.url.host == "ap-test.exness.com"
        a = f"/v1/configuration/accounts/{ACCOUNT}"
        t = f"/v1/trading/accounts/{ACCOUNT}"
        if self.extra and (r := self.extra(req)) is not None:
            return r
        if p == a + "/account":
            return httpx.Response(200, json={"account_id": ACCOUNT, "create_date": "2026-01-01", "settings": {
                "currency": "USD", "leverage": "100", "trade_mode": "enabled", "account_status": "active", "execution_mode": "market"}})
        if p == a + "/instruments":
            return httpx.Response(200, json={"instruments": ["EURUSDm", "XAUUSDm", "GBPUSDm"]})
        if p.startswith(a + "/instruments/") and p.endswith("/conditions"):
            sym = p.split("/")[-2]
            gold = sym.startswith("XAU")
            return httpx.Response(200, json={"instrument": sym, "point_digits": 3 if gold else 5,
                                             "contract_size": "100" if gold else "100000", "volume_min": "0.01",
                                             "volume_step": "0.01", "volume_max": "200", "margin_percent": "1"})
        if p == t + "/snapshot":
            return httpx.Response(200, json={"positions": [x for x in self.positions.values() if x["state"] == "open"],
                                             "orders": list(self.orders.values()),
                                             "account_state": {"balance": "1000.00", "equity": "1003.50", "used_margin": "20.00"}})
        if p.startswith(t + "/operations/"):
            return httpx.Response(200, json=self.ops[p.rsplit("/", 1)[1]])
        if p == t + "/positions" and req.method == "POST":
            key = h["EXN-IDEMPOTENCY-KEY"]
            body = json.loads(req.content)
            self.sent.append(body)
            if key in self.idem_seen:  # Exness answers a repeated key with the same operation
                return httpx.Response(202, json={"operation_id": self.idem_seen[key], "status": "accepted"})
            if self.mode == "reject":
                return self._ack("rejected", "Not enough money")
            pid = self._id()
            self.positions[pid] = {"position_id": pid, "direction": body["side"], "instrument": body["instrument"],
                                   "volume": body["volume"], "initial_volume": body["volume"], "open_price": "1.10012",
                                   "state": "open", "create_time": datetime.now(timezone.utc).isoformat(), "commission": "-0.70"}
            if not self.no_sltp:
                oid = self._id()
                self.orders[oid] = {"order_id": oid, "position_id": pid, "order_type": "sltp", "state": "placed",
                                    "stop_loss_price": body["stop_loss_price"], "take_profit_price": body.get("take_profit_price"),
                                    "create_time": "x"}
            r = self._ack()
            self.idem_seen[key] = r.json()["operation_id"]
            if self.mode == "timeout_after_fill":
                raise httpx.ReadTimeout("lost answer")
            return r
        if p == t + "/orders" and req.method == "POST":
            body = json.loads(req.content)
            assert body["type"] == "sltp"
            oid = self._id()
            self.orders[oid] = {"order_id": oid, "position_id": body["position_id"], "order_type": "sltp", "state": "placed",
                                "stop_loss_price": body.get("stop_loss_price"), "take_profit_price": body.get("take_profit_price"), "create_time": "x"}
            return self._ack()
        if p.startswith(t + "/orders/") and req.method == "PATCH":
            o = self.orders[p.rsplit("/", 1)[1]]
            o.update({k: v for k, v in json.loads(req.content).items() if k in ("stop_loss_price", "take_profit_price")})
            return self._ack()
        if p.startswith(t + "/positions/") and req.method == "DELETE":
            pid = p.rsplit("/", 1)[1]
            pos = self.positions.get(pid)
            if not pos or pos["state"] != "open":
                return httpx.Response(404, json={"message": "Position not found"})
            vol = req.url.params.get("volume")
            closed = vol or pos["volume"]
            self.deals.append({"event_time": "x", "deal": {"deal_id": self._id(), "position_id": pid, "type": "close",
                                                           "price": "1.10050", "volume": closed,
                                                           "profit": {"amount": "3.80" if not vol else "1.90", "currency": "USD"},
                                                           "commission": "-0.70", "create_time": datetime.now(timezone.utc).isoformat()}})
            if vol:
                pos["volume"] = f"{float(pos['volume']) - float(vol):.2f}"
            else:
                pos["state"] = "closed"
            return self._ack()
        if p == f"/v1/history/accounts/{ACCOUNT}/deals":
            return httpx.Response(200, json={"items": self.deals, "has_more": False})
        return httpx.Response(404, json={"message": f"no route {req.method} {p}"})


@pytest.fixture
def fx():
    eb._SHARED.clear()  # each test starts with nothing remembered about the account
    return FakeExness()


def broker(db, fx, env="practice"):  # noqa: F811
    return eb.ExnessBroker(db, {"api_key": API_KEY, "private_key": HEX, "gateway": "https://api.exness.com"}, ACCOUNT, env,
                           transport=httpx.MockTransport(fx.handle), sleep=lambda s: None)


def test_keys_and_addresses():
    assert eb.load_key(HEX).public_key().public_bytes_raw() == PRIV.public_key().public_bytes_raw()
    with pytest.raises(BrokerError):
        eb.load_key("nope")
    with pytest.raises(BrokerError):
        eb.load_key(HEX[:64] + "00" * 32)  # public half doesn't match
    assert eb.safe_origin("https://api.exness.com/") == "https://api.exness.com"
    for bad in ("http://api.exness.com", "https://exness.com.evil.io", "https://api.exness.com/x", "https://evil.com"):
        with pytest.raises(BrokerError):
            eb.safe_origin(bad)
    assert eb.idem_key("paper:1:a b") == "paper-1-a-b"


def test_account_specs_and_lots(db, fx):  # noqa: F811
    b = broker(db, fx)
    s = b.summary()
    assert (s.currency, s.balance, s.nav, s.margin_used) == ("USD", 1000.0, 1003.5, 20.0)
    assert b.symbol("EUR_USD") == "EURUSDm" and b.symbol("XAU_USD") == "XAUUSDm" and b.symbol("USD_JPY") is None
    spec = b.instrument_specs(["EUR_USD", "XAU_USD", "USD_JPY"])
    assert spec["EUR_USD"]["min_units"] == 1000 and spec["EUR_USD"]["unit_step"] == 1000 and spec["USD_JPY"]["available"] is False
    assert str(b.lots_for("EUR_USD", 12345)) == "0.12" and b.lots_for("EUR_USD", 999) == 0  # always rounded DOWN


def test_open_records_exness_fill_and_never_sends_twice(db, fx):  # noqa: F811
    b = broker(db, fx)
    coid = f"fxai-7-{int(NOW.timestamp())}"
    pos = b.open(client_order_id=coid, instrument="EUR_USD", direction=1, units=12345, stop=1.0980, target=1.1040,
                 quote=QUOTE, meta=META, now=NOW)
    assert pos.units == 12000 and float(pos.entry_price) == 1.10012 and float(pos.stop) == 1.098 and float(pos.target) == 1.104
    assert fx.sent[0] == {"instrument": "EURUSDm", "side": "buy", "volume": "0.12", "stop_loss_price": "1.09800",
                          "comment": coid[:31], "take_profit_price": "1.10400"}
    again = b.open(client_order_id=coid, instrument="EUR_USD", direction=1, units=12345, stop=1.0980, target=1.1040,
                   quote=QUOTE, meta=META, now=NOW)
    assert again.id == pos.id and len(fx.sent) == 1
    assert b.open_trades()[0]["stopLossOrder"]["price"] == "1.09800"


def test_lost_answer_is_found_not_resent(db, fx):  # noqa: F811
    fx.mode = "timeout_after_fill"
    b = broker(db, fx)
    pos = b.open(client_order_id=f"fxai-8-{int(NOW.timestamp())}", instrument="EUR_USD", direction=-1, units=5000,
                 stop=1.1030, target=None, quote=QUOTE, meta=META, now=NOW - timedelta(minutes=1))
    assert pos.direction == -1 and len(fx.sent) == 1


def test_rejected_order_and_too_small(db, fx):  # noqa: F811
    b = broker(db, fx)
    fx.mode = "reject"
    with pytest.raises(BrokerRejected, match="Not enough money"):
        b.open(client_order_id="fxai-9-1797800000", instrument="EUR_USD", direction=1, units=5000, stop=1.098,
               target=None, quote=QUOTE, meta=META, now=NOW)
    with pytest.raises(BrokerRejected, match="smallest"):
        b.open(client_order_id="fxai-10-1797800000", instrument="EUR_USD", direction=1, units=500, stop=1.098,
               target=None, quote=QUOTE, meta=META, now=NOW)
    assert db.scalar(select(Position.id)) is None


def test_missing_stop_is_attached(db, fx):  # noqa: F811
    fx.no_sltp = True
    b = broker(db, fx)
    pos = b.open(client_order_id="fxai-11-1797800000", instrument="EUR_USD", direction=1, units=5000, stop=1.0980,
                 target=1.1040, quote=QUOTE, meta=META, now=NOW - timedelta(minutes=5))
    sl = [o for o in fx.orders.values() if o["position_id"] == pos.broker_trade_id]
    assert sl and sl[0]["stop_loss_price"] == "1.09800" and sl[0]["take_profit_price"] == "1.10400"


def test_move_stop_partial_and_close(db, fx):  # noqa: F811
    b = broker(db, fx)
    pos = b.open(client_order_id="fxai-12-1797800000", instrument="EUR_USD", direction=1, units=20000, stop=1.0980,
                 target=1.1040, quote=QUOTE, meta=META, now=NOW - timedelta(minutes=5))
    b.move_stop(pos, 1.0995)
    assert float(pos.stop) == 1.0995 and any(o["stop_loss_price"] == "1.09950" for o in fx.orders.values())
    got = b.close_part(pos, 10000, 1.1005, NOW)
    assert got == 1.9 and pos.units == 10000 and fx.positions[pos.broker_trade_id]["volume"] == "0.10"
    b.close(pos, None, "manual close", NOW)
    assert pos.status == "closed" and float(pos.exit_price) == 1.1005 and float(pos.pnl_usd) == round(3.8 + 1.9, 2)
    assert b.close(pos, None, "again", NOW).status == "closed"  # closing twice does nothing


def test_closed_at_exness_is_synced(db, fx):  # noqa: F811
    b = broker(db, fx)
    pos = b.open(client_order_id="fxai-13-1797800000", instrument="EUR_USD", direction=1, units=5000, stop=1.0980,
                 target=1.1040, quote=QUOTE, meta=META, now=NOW - timedelta(minutes=5))
    fx.positions[pos.broker_trade_id]["state"] = "closed"  # target hit at Exness
    fx.deals.append({"event_time": "x", "deal": {"deal_id": "999", "position_id": pos.broker_trade_id, "type": "close",
                                                 "price": "1.10400", "profit": {"amount": "14.40", "currency": "USD"},
                                                 "commission": "-0.35", "create_time": datetime.now(timezone.utc).isoformat()}})
    from app.execution.reconcile import reconcile
    out = reconcile(db, b)
    db.refresh(pos)
    assert out["closed"] == 1 and pos.status == "closed" and pos.exit_reason == "target (broker)" and float(pos.pnl_usd) == 14.4


def test_live_needs_permission(db, fx):  # noqa: F811
    with pytest.raises(BrokerError):
        eb.ExnessBroker(db, {"api_key": API_KEY, "private_key": HEX}, ACCOUNT, "live")
    with pytest.raises(BrokerError, match="digits"):
        eb.ExnessBroker(db, {"api_key": API_KEY, "private_key": HEX}, "abc", "practice")


def test_connect_stores_keys_encrypted(db, fx):  # noqa: F811
    make = lambda c: eb.ExnessBroker(db, c, ACCOUNT, "practice", transport=httpx.MockTransport(fx.handle), sleep=lambda s: None)  # noqa: E731
    row, info = svc.connect_exness(db, "practice", ACCOUNT, API_KEY, HEX, "https://api.exness.com", "", broker_factory=make)
    assert info["currency"] == "USD" and row.label == "Exness demo" and row.extra["access_point"] == "https://ap-test.exness.com"
    stored = db.scalar(select(BrokerAccount.token_encrypted).where(BrokerAccount.id == row.id))
    assert HEX not in stored and API_KEY not in stored
    with pytest.raises(svc.BrokerSetupError, match="exness.com"):
        svc.connect_exness(db, "practice", ACCOUNT, API_KEY, HEX, "https://evil.example.com", "", broker_factory=make)
    with pytest.raises(svc.BrokerSetupError, match="private key"):
        svc.connect_exness(db, "practice", ACCOUNT, API_KEY, "not-a-key", "", "", broker_factory=make)
    assert svc.as_dict(row, None)["detail"].startswith("Exness API key")


def test_exness_prices_gold_for_the_platform(db, fx):
    """Exness supplies gold prices and candles (from bid/ask candles) when the data account doesn't price gold."""
    now = datetime.now(timezone.utc)

    def market(req):
        p = req.url.path
        if not p.endswith("/candles"):
            return None
        q = req.url.params
        assert q["instrument"] == "XAUUSDm" and q["price_type"] == "both"
        step = {"S5": 5, "M15": 900, "H1": 3600}[q["timeframe"]]
        n = int(q["count"])
        base = now.replace(microsecond=0) - timedelta(seconds=step * abs(n))
        rows = [{"time": (base + timedelta(seconds=step * k)).isoformat(), "volume": 9,
                 "bid": {"open": 2650.10, "high": 2651.0, "low": 2649.0, "close": 2650.40},
                 "ask": {"open": 2650.30, "high": 2651.2, "low": 2649.2, "close": 2650.60}} for k in range(abs(n))]
        return httpx.Response(200, json={"candles": rows})

    fx.extra = market
    b = broker(db, fx)
    q = b.get_quotes(["XAU_USD", "EUR_JPY"])  # EUR_JPY is not on this account: skipped, no error
    assert len(q) == 1 and q[0].instrument == "XAU_USD" and q[0].bid == 2650.40 and q[0].ask == 2650.60 and q[0].tradeable
    bars = b.get_candles("XAU_USD", "M15", 50)
    assert len(bars) == 50 and bars[0].close == pytest.approx(2650.50) and bars[0].spread == pytest.approx(0.20)
    assert bars[0].complete


def test_exness_is_asked_once_and_pauses_when_told_to_slow_down(db, fx):  # noqa: F811
    """The app makes a new connection for every page load and bot check. They share what Exness already said
    (server, instrument names, contract sizes, account settings, a price for 10 s), and when Exness answers
    'too many requests' every read pauses for a minute instead of asking again."""
    seen = []
    real = fx.handle

    def counting(req):
        seen.append(req.url.path)
        return real(req)

    fx.handle = counting
    for _ in range(5):
        b = broker(db, fx)
        b.summary()
        b.lots_for("EUR_USD", 10000)
    paths = lambda part: [p for p in seen if p.endswith(part)]  # noqa: E731
    assert len(paths("/access-point")) == 1 and len(paths("/instruments")) == 1 and len(paths("/account")) == 1
    assert len(paths("/conditions")) == 1 and len(paths("/snapshot")) == 5  # positions and money stay fresh

    def limited(req):
        seen.append(req.url.path)
        return httpx.Response(429, json={"error": "REQUEST_RATE_LIMIT"})

    fx.handle = limited
    n = len(seen)
    with pytest.raises(BrokerUncertain, match="slow down"):
        broker(db, fx).snapshot()
    with pytest.raises(BrokerUncertain, match="slow down"):
        broker(db, fx).snapshot()  # paused: Exness is not asked again
    assert len(seen) == n + 1


def test_exness_long_history_comes_in_pages(db, fx):  # noqa: F811
    """SLP needs ~1,300 fifteen-minute candles; Exness gives 1,000 per request: the broker reads two pages."""
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    end -= timedelta(minutes=end.minute % 15)
    calls = []

    def market(req):
        if not req.url.path.endswith("/candles"):
            return None
        q = req.url.params
        frm, n = datetime.fromisoformat(q["from"].replace("Z", "+00:00")), int(q["count"])
        calls.append(n)
        assert n < 0 and abs(n) <= 1000
        last = min(frm, end) - timedelta(minutes=15) if frm <= end else end
        rows = [{"time": (last - timedelta(minutes=15 * k)).isoformat(), "volume": 1,
                 "bid": {"open": 2650.1, "high": 2651.0, "low": 2649.0, "close": 2650.4},
                 "ask": {"open": 2650.3, "high": 2651.2, "low": 2649.2, "close": 2650.6}} for k in range(abs(n))][::-1]
        return httpx.Response(200, json={"candles": rows})

    fx.extra = market
    bars = broker(db, fx).get_candles("XAU_USD", "M15", 1300)
    assert len(calls) == 2 and len(bars) == 1300
    times = [b.time for b in bars]
    assert times == sorted(times) and len(set(times)) == 1300
    assert all((b - a) == timedelta(minutes=15) for a, b in zip(times, times[1:]))
    # the next check (a minute later) asks only for the newest few candles and keeps the held history
    calls.clear()
    again = broker(db, fx).get_candles("XAU_USD", "M15", 1300)
    assert calls == [-30] and len(again) == 1300
    assert [b.time for b in again] == times
