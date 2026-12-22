"""MetaTrader 4/5 through MetaApi: connect without storing the MT password, platform cap, verified fills,
lot rounding never adds risk, no double orders, broker-side closes, removal at MetaApi."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select, text

from app.core import crypto
from app.core.config import get_settings
from app.db.models import BrokerAccount, Decision, Position
from app.execution import metaapi_broker as mb
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic

MT_PASSWORD = "Mt-Secret-Pass-987"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class MockMetaApi:
    def __init__(self):
        self.positions: dict[str, dict] = {}
        self.deals: dict[str, list] = {}
        self.next_id = 500
        self.orders, self.created, self.removed = [], [], []
        self.mode = "fill"  # fill | timeout_after_fill | timeout_no_fill | reject
        self.connected = True
        self.symbols = ["EURUSD", "GBPUSD", "USDJPY"]
        self.tids, self.pending_202 = [], 0
        self.region_in_create = True

    def prov(self, req: httpx.Request):
        if req.method == "POST" and req.url.path == "/users/current/accounts":
            body = json.loads(req.content)
            assert req.headers.get("transaction-id") and req.headers.get("auth-token") == "meta-tok"
            self.tids.append(req.headers["transaction-id"])
            if self.pending_202:
                self.pending_202 -= 1
                return httpx.Response(202, headers={"retry-after": "3"}, json={})
            if body["server"] == "Nope-Demo":
                return httpx.Response(400, json={"id": 3, "error": "ValidationError", "message": "bad",
                                                 "details": "E_SRV_NOT_FOUND"})
            self.created.append(body)
            out = {"id": f"acc-{len(self.created):04d}-abcd", "state": "DEPLOYED"}
            return httpx.Response(201, json=out | ({"region": "london"} if self.region_in_create else {}))
        if req.method == "GET" and req.url.path.startswith("/users/current/accounts/"):
            return httpx.Response(200, json={"id": req.url.path.rsplit("/", 1)[1], "region": "london"})
        if req.method == "DELETE":
            self.removed.append(req.url.path.rsplit("/", 1)[1])
            return httpx.Response(204)
        return httpx.Response(404, json={"message": "?"})

    def client(self, req: httpx.Request):
        assert req.url.host == "mt-client-api-v1.london.agiliumtrade.ai"
        if not self.connected:
            return httpx.Response(504, json={"message": "Account is not connected to broker yet"})
        path = req.url.path.split("/accounts/", 1)[1].split("/", 1)[1]
        if path == "account-information":
            upl = sum(p["profit"] for p in self.positions.values())
            return httpx.Response(200, json={"currency": "USD", "balance": 10000, "equity": 10000 + upl, "margin": 100,
                                             "freeMargin": 9900})
        if path == "positions":
            return httpx.Response(200, json=list(self.positions.values()))
        if path.startswith("positions/"):
            p = self.positions.get(path.split("/")[1])
            return httpx.Response(200, json=p) if p else httpx.Response(404, json={"message": "not found"})
        if path == "symbols":
            return httpx.Response(200, json=self.symbols)
        if path.startswith("symbols/") and path.endswith("/current-price"):
            sym = path.split("/")[1]
            if sym not in self.symbols:
                return httpx.Response(404, json={"message": "unknown symbol"})
            return httpx.Response(200, json={"symbol": sym, "bid": 2650.1, "ask": 2650.45,
                                             "time": iso(datetime.now(timezone.utc))})
        if path.startswith("symbols/") and path.endswith("/specification"):
            if path.split("/")[1] not in self.symbols:
                return httpx.Response(404, json={"message": "unknown symbol"})
            return httpx.Response(200, json={"symbol": path.split("/")[1], "contractSize": 100000, "minVolume": 0.01,
                                             "maxVolume": 100, "volumeStep": 0.01, "digits": 5})
        if path.startswith("history-deals/position/"):
            return httpx.Response(200, json=self.deals.get(path.rsplit("/", 1)[1], []))
        if path == "trade":
            b = json.loads(req.content)
            self.orders.append(b)
            if b["actionType"] == "POSITION_CLOSE_ID":
                p = self.positions.pop(b["positionId"], None)
                if not p:
                    return httpx.Response(200, json={"numericCode": 10013, "stringCode": "TRADE_RETCODE_INVALID"})
                self.close_deals(p, 1.1003, 30.0)
                return httpx.Response(200, json={"numericCode": 10009, "stringCode": "TRADE_RETCODE_DONE"})
            mode, self.mode = self.mode, "fill"
            if mode == "reject":
                return httpx.Response(200, json={"numericCode": 10019, "stringCode": "TRADE_RETCODE_NO_MONEY",
                                                 "message": "Not enough money"})
            if mode == "timeout_no_fill":
                raise httpx.ReadTimeout("slow")
            pid = str(self.next_id)
            self.next_id += 1
            buy = b["actionType"] == "ORDER_TYPE_BUY"
            self.positions[pid] = {"id": pid, "type": "POSITION_TYPE_BUY" if buy else "POSITION_TYPE_SELL",
                                   "symbol": b["symbol"], "volume": b["volume"], "openPrice": 1.10014 if buy else 1.09996,
                                   "stopLoss": b.get("stopLoss"), "takeProfit": b.get("takeProfit"), "time": iso(NOW),
                                   "clientId": b.get("clientId"), "profit": 0.0, "commission": -1.5}
            self.deals[pid] = [{"id": "d1", "entryType": "DEAL_ENTRY_IN", "price": 1.10014, "volume": b["volume"],
                                "profit": 0, "swap": 0, "commission": -1.5, "time": iso(NOW)}]
            if mode == "timeout_after_fill":
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json={"numericCode": 10009, "stringCode": "TRADE_RETCODE_DONE", "positionId": pid,
                                             "orderId": "9"})
        return httpx.Response(404, json={"message": f"unexpected {path}"})

    def md(self, req: httpx.Request):
        assert req.url.host == "mt-market-data-client-api-v1.london.agiliumtrade.ai"
        sym = req.url.path.split("/symbols/")[1].split("/")[0]
        if sym not in self.symbols:
            return httpx.Response(404, json={"message": "unknown symbol"})
        assert req.url.path.endswith("/timeframes/1h/candles")
        end = datetime.fromisoformat(req.url.params["startTime"].replace("Z", "+00:00")) if "startTime" in req.url.params \
            else datetime(2026, 12, 2, 5, tzinfo=timezone.utc)
        first = datetime(2026, 12, 1, tzinfo=timezone.utc)
        out = []
        for k in range(int(req.url.params["limit"])):
            t = end - timedelta(hours=k)
            if t < first:
                break
            out.append({"time": iso(t), "open": 2650.0, "high": 2652.0, "low": 2649.0, "close": 2651.0,
                        "tickVolume": 5, "spread": 35})
        return httpx.Response(200, json=out)  # newest first, as MetaApi reads backwards

    def route(self, req: httpx.Request):
        return self.md(req) if req.url.host.startswith("mt-market-data") else self.client(req)

    def close_deals(self, p, price, profit, when=None):
        self.deals[p["id"]].append({"id": "d2", "entryType": "DEAL_ENTRY_OUT", "price": price, "volume": p["volume"],
                                    "profit": profit, "swap": -0.2, "commission": -1.5,
                                    "time": iso(when or NOW + timedelta(hours=1))})


@pytest.fixture
def meta(monkeypatch):
    m = MockMetaApi()
    s = get_settings()
    monkeypatch.setattr(s, "metaapi_token", "meta-tok")
    monkeypatch.setattr(s, "metaapi_max_accounts", 2)
    real_b, real_p = mb.MetaApiBroker.__init__, mb.MetaApiProvisioning.__init__

    def binit(self, db, token, account_id, region, environment="practice", suffix="", transport=None, timeout=20.0,
              allow_live=False):
        real_b(self, db, token, account_id, region, environment, suffix, httpx.MockTransport(m.route), timeout, allow_live)

    def pinit(self, token, transport=None, timeout=30.0):
        real_p(self, token, httpx.MockTransport(m.prov), timeout)

    monkeypatch.setattr(mb.time, "sleep", lambda s: m.tids.append(f"slept {s}"))

    monkeypatch.setattr(mb.MetaApiBroker, "__init__", binit)
    monkeypatch.setattr(mb.MetaApiProvisioning, "__init__", pinit)
    return m


def connect(client, auth, **kw):
    body = {"environment": "practice", "platform": "mt5", "login": "51234567", "password": MT_PASSWORD,
            "server": "ICMarketsSC-Demo", "label": ""} | kw
    return client.post("/api/brokers/metaapi", headers=auth, json=body)


def start(client, auth, db, meta):
    r = connect(client, auth)
    assert r.status_code == 201, r.text
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    r2 = client.post("/api/system/broker", headers=auth, json={"broker": "metaapi_practice", "account": r.json()["id"]})
    assert r2.status_code == 200, r2.text
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 200


def positions(db):
    db.expire_all()
    return db.scalars(select(Position).order_by(Position.id)).all()


def decisions(db):
    db.expire_all()
    return db.scalars(select(Decision).order_by(Decision.id)).all()


def test_hidden_without_token(client, auth):
    d = client.get("/api/brokers", headers=auth).json()
    assert d["kinds"] == {"oanda": True, "capital": True, "exness": True, "metaapi": False, "ctrader": False}
    assert connect(client, auth).status_code == 403


def test_connect_never_stores_mt_password(client, auth, db, meta):
    r = connect(client, auth, label="My MT5")
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["kind"] == "metaapi" and a["account_id"] == "51234567" and a["currency"] == "USD" and a["broker"] == "metaapi_practice"
    assert a["connecting"] is False and a["check_error"] is None and "ICMarketsSC-Demo" in a["detail"]
    assert meta.created[0]["password"] == MT_PASSWORD and meta.created[0]["platform"] == "mt5"
    row = db.scalar(select(BrokerAccount))
    assert row.extra["region"] == "london" and crypto.decrypt(row.token_encrypted) == ""
    dump = db.execute(text("SELECT row_to_json(b)::text FROM broker_accounts b")).scalar()
    assert MT_PASSWORD not in dump
    assert MT_PASSWORD not in json.dumps(client.get("/api/brokers", headers=auth).json())


def test_connect_errors_and_platform_cap(client, auth, meta):
    r = connect(client, auth, server="Nope-Demo")
    assert r.status_code == 400 and "server name" in r.json()["detail"]
    assert connect(client, auth, login="12ab").status_code == 400
    assert connect(client, auth, environment="live").status_code == 403  # real money is off on this server
    assert connect(client, auth).status_code == 201
    assert connect(client, auth, login="7654321").status_code == 201
    r = connect(client, auth, login="9999999")
    assert r.status_code == 409 and "MetaTrader places" in r.json()["detail"]


def test_still_connecting_then_check(client, auth, meta):
    meta.connected = False
    r = connect(client, auth)
    assert r.status_code == 201 and r.json()["connecting"] is True and "Connecting" in r.json()["check_error"]
    meta.connected = True
    c = client.post(f"/api/brokers/{r.json()['id']}/check", headers=auth).json()
    assert c["ok"] is True and c["check_error"] is None


def test_symbol_suffix_is_found(client, auth, db, meta):
    meta.symbols = ["EURUSD.r", "GBPUSD.r", "USDJPY.r"]
    connect(client, auth)
    assert db.scalar(select(BrokerAccount)).extra["suffix"] == ".r"


def test_fill_from_broker_with_lots_rounded_down(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    run_cycle(db, NOW)
    [p] = positions(db)
    [o] = meta.orders
    assert o["actionType"] == "ORDER_TYPE_BUY" and o["symbol"] == "EURUSD" and o["volume"] == 0.23  # 23809 units -> 0.23 lots
    assert o["stopLoss"] == 1.098 and o["takeProfit"] == 1.104 and o["clientId"].startswith("fxai-")
    assert p.broker == "metaapi_practice" and p.units == 23000 and float(p.entry_price) == pytest.approx(1.10014)
    assert float(p.risk_usd) <= 50.0 and float(p.stop) == 1.098 and float(p.cost_usd) == 1.5
    assert "Filled at MetaTrader demo" in decisions(db)[0].reason
    run_cycle(db, NOW + timedelta(minutes=1))
    assert len(meta.orders) == 1 and len(positions(db)) == 1  # never sent twice


def test_lost_answer_after_fill_is_found_by_client_id(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    meta.mode = "timeout_after_fill"
    run_cycle(db, NOW)
    [p] = positions(db)
    assert len(meta.orders) == 1 and p.broker_trade_id == "500" and decisions(db)[-1].outcome == "approved"


def test_timeout_without_fill_then_reject(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    meta.mode = "timeout_no_fill"
    run_cycle(db, NOW)
    assert decisions(db)[-1].outcome == "unverified" and positions(db) == []
    fake.last_h1 += timedelta(hours=1)
    meta.mode = "reject"
    run_cycle(db, NOW + timedelta(hours=1))
    assert decisions(db)[-1].outcome == "broker_rejected" and "Not enough money" in decisions(db)[-1].reason
    assert positions(db) == []


def test_too_small_for_one_lot_step_sends_nothing(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    rs = st.risk_settings(db)
    rs.risk_per_trade_pct = 0.05  # $5 risk on 20 pips = ~2380 units -> 0.02 lots is fine; make it smaller:
    db.commit()
    meta_spec = mb.MetaApiBroker.spec

    def big_min(self, inst):
        return meta_spec(self, inst) | {"minVolume": 0.1}
    import unittest.mock as um
    with um.patch.object(mb.MetaApiBroker, "spec", big_min):
        run_cycle(db, NOW)
    # Pro upgrade A: the risk engine knows the broker's minimum (from the symbol spec) and rejects the
    # trade before anything is sent, instead of the broker layer skipping it afterwards.
    assert meta.orders == [] and decisions(db)[-1].outcome in ("rejected", "broker_rejected")
    assert "minimum" in decisions(db)[-1].reason or "smallest trade size" in decisions(db)[-1].reason


def test_manual_close_and_broker_side_stop(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    run_cycle(db, NOW)
    pid = positions(db)[0].id
    r = client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200, r.text
    [p] = positions(db)
    assert p.status == "closed" and float(p.exit_price) == 1.1003 and float(p.pnl_usd) == pytest.approx(30 - 0.2 - 3.0)
    # next bar: a new trade, then the broker's stop closes it
    fake.last_h1 += timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=1))
    p2 = positions(db)[-1]
    bp = meta.positions.pop(p2.broker_trade_id)
    meta.close_deals(bp, 1.098, -46.0, NOW + timedelta(hours=1, minutes=30))
    run_cycle(db, NOW + timedelta(hours=1, minutes=31))
    p2 = positions(db)[-1]
    assert p2.status == "closed" and p2.exit_reason == "stop (broker)" and float(p2.pnl_usd) == pytest.approx(-46 - 0.2 - 3.0)


def test_unknown_position_stops_new_trades(client, auth, db, fake, meta):
    start(client, auth, db, meta)
    meta.positions["900"] = {"id": "900", "type": "POSITION_TYPE_SELL", "symbol": "GBPUSD", "volume": 0.1, "openPrice": 1.27,
                             "time": iso(NOW), "clientId": None, "profit": 0.0}
    run_cycle(db, NOW)
    s = st.system_state(db)
    assert s.new_trades_enabled is False and "opened outside the platform" in s.reconcile_issues[0]
    assert meta.orders == []


def test_remove_deletes_at_metaapi(client, auth, db, meta):
    a = connect(client, auth).json()
    assert client.delete(f"/api/brokers/{a['id']}", headers=auth).status_code == 204
    assert meta.removed == ["acc-0001-abcd"] and db.scalar(select(BrokerAccount)) is None


def test_live_account_needs_unlock(client, auth, db, fake, meta, monkeypatch):
    monkeypatch.setattr(get_settings(), "live_trading_enabled", True)
    a = connect(client, auth, environment="live").json()
    assert a["broker"] == "metaapi_live"
    r = client.post("/api/system/broker", headers=auth, json={"broker": "metaapi_live", "account": a["id"]})
    assert r.status_code == 403 and "Turn it on" in r.json()["detail"]
    r = client.post("/api/system/broker", headers=auth, json={"broker": "metaapi_practice", "account": a["id"]})
    assert r.status_code == 409  # a real-money account can't be used as a demo
    r = client.post("/api/system/broker", headers=auth, json={"broker": "ctrader_live", "account": a["id"]})
    assert r.status_code == 403  # still locked


def test_ready_for_the_key_setup_is_safe_to_retry(client, auth, db, meta):
    """Adding the MetaApi key is all that's needed: slow broker detection, a missing region and a second press of
    Connect never make a second (billed) account."""
    meta.pending_202, meta.region_in_create = 2, False
    r = connect(client, auth)
    assert r.status_code == 201, r.text
    assert "slept 3.0" in meta.tids and len(meta.created) == 1
    sent = [t for t in meta.tids if not t.startswith("slept")]
    assert len(set(sent)) == 1  # the same transaction id on every retry
    assert meta.created[0]["reliability"] == "regular" and meta.created[0]["type"] == "cloud-g2"
    assert db.scalar(select(BrokerAccount)).extra["region"] == "london"  # read back from MetaApi
    meta.tids.clear()
    connect(client, auth)  # pressing Connect again within the hour reuses the same id
    assert len(set(t for t in meta.tids if not t.startswith("slept"))) == 1 and meta.tids[0] == sent[0]


def test_gold_uses_metatrader_prices_when_the_data_account_has_none(client, auth, db, fake, meta):
    meta.symbols = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    start(client, auth, db, meta)
    client.post("/api/market/catalogue/refresh", headers=auth)
    rows = {x["instrument"]: x for x in client.get("/api/market/catalogue", headers=auth).json()["instruments"]}
    assert rows["XAU_USD"]["price_source"] == "broker" and rows["XAG_USD"]["priced"] is False
    prices = {p["instrument"]: p for p in client.get("/api/market/prices", headers=auth).json()["prices"]}
    assert prices["XAU_USD"]["ask"] == 2650.45 and prices["XAU_USD"]["source"] == "MetaTrader"
    from app.lab import history
    from app.market_data import service
    c = service.get_candles(db, "XAU_USD", "H1", 5)
    assert c["source"] == "metaapi_practice" and [x["time"] for x in c["candles"]] == sorted(x["time"] for x in c["candles"])

    class Ctx:
        partial = {}

        def progress(self, *a):
            pass
    out = history.sync(Ctx(), db, ["XAU_USD"], "H1", 0.5)
    assert out["saved"]["XAU_USD"] >= 29
