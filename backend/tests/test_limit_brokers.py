"""Each broker's limit-order calls against its fake: the order goes out WITH its stop and target (and an expiry where
the broker supports one), a waiting order reads 'pending', a fill becomes a recorded trade, and cancel works.
These fakes follow each broker's published API; none of this has been run against the real brokers."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.db.models import PendingOrder, Position
from tests.test_ctrader_broker import ct  # noqa: F401
from tests.test_trading import db  # noqa: F401

NOW = datetime.now(timezone.utc).replace(microsecond=0)
EXP = NOW + timedelta(hours=2)


def make_po(db, broker_name, coid="fxai-l1-1797000000", instrument="EUR_USD", entry=1.0990, units=10000):  # noqa: F811
    po = PendingOrder(deployment_id=1, client_order_id=coid, broker=broker_name, strategy="slp", version="1.0",
                      instrument=instrument, direction=1, units=units, entry=entry, stop=round(entry - 0.0020, 5),
                      target=round(entry + 0.0050, 5), invalid_close=round(entry - 0.0015, 5), risk_usd=20, bar_time=NOW,
                      active_from=NOW, expires_at=EXP, status="waiting", reason="SLP test", proposal={},
                      created_at=NOW, placed_at=NOW - timedelta(minutes=1))
    db.add(po)
    db.commit()
    return po


# ---------------- OANDA ----------------

class FakeOanda:
    def __init__(self):
        self.orders, self.trades, self.sent = {}, {}, []

    def handle(self, req):
        p = req.url.path.removeprefix("/v3/accounts/001")
        if p == "/orders" and req.method == "POST":
            o = json.loads(req.content)["order"]
            self.sent.append(o)
            self.orders[o["clientExtensions"]["id"]] = {"id": "77", "state": "PENDING", **o}
            return httpx.Response(201, json={"orderCreateTransaction": {"id": "77", "type": "LIMIT_ORDER"}})
        if p.startswith("/orders/@") and req.method == "GET":
            o = self.orders.get(p.split("@", 1)[1])
            return httpx.Response(200, json={"order": o}) if o else httpx.Response(404, json={"errorMessage": "no"})
        if p.startswith("/orders/@") and p.endswith("/cancel"):
            o = self.orders.get(p.split("@", 1)[1].removesuffix("/cancel"))
            if not o:
                return httpx.Response(404, json={"errorMessage": "no"})
            o["state"] = "CANCELLED"
            return httpx.Response(200, json={"orderCancelTransaction": {"id": "78"}})
        if p.startswith("/trades/@"):
            t = self.trades.get(p.split("@", 1)[1])
            return httpx.Response(200, json={"trade": t}) if t else httpx.Response(404, json={"errorMessage": "no"})
        return httpx.Response(404, json={"errorMessage": f"no route {req.method} {p}"})

    def fill(self, coid):
        o = self.orders[f"o-{coid}"]
        o["state"] = "FILLED"
        self.trades[coid] = {"id": "900", "instrument": o["instrument"], "price": o["price"], "currentUnits": o["units"],
                             "initialUnits": o["units"], "openTime": NOW.strftime("%Y-%m-%dT%H:%M:%S.000000000Z"),
                             "clientExtensions": {"id": coid}}


def test_oanda_limit_order(db):  # noqa: F811
    from app.execution.oanda_broker import OandaBroker
    f = FakeOanda()
    b = OandaBroker(db, "tok", "001", "practice", transport=httpx.MockTransport(f.handle))
    po = make_po(db, b.name)
    b.place_limit(po)
    [o] = f.sent
    assert o["type"] == "LIMIT" and o["price"] == "1.09900" and o["units"] == "10000" and o["timeInForce"] == "GTD"
    assert o["stopLossOnFill"]["price"] == "1.09700" and o["takeProfitOnFill"]["price"] == "1.10400"
    assert o["tradeClientExtensions"]["id"] == po.client_order_id and o["gtdTime"].startswith(EXP.strftime("%Y-%m-%dT%H:%M"))
    assert po.broker_order_id == "77" and b.limit_state(po, NOW) == "pending"
    f.fill(po.client_order_id)
    assert b.limit_state(po, NOW) == "filled"
    pos = db.get(Position, po.position_id)
    assert pos.client_order_id == po.client_order_id and pos.broker_trade_id == "900" and float(pos.entry_price) == 1.099
    assert float(pos.stop) == 1.097 and float(pos.target) == 1.104 and float(pos.risk_usd) == pytest.approx(20.0)
    po2 = make_po(db, b.name, coid="fxai-l1-1797000900")
    b.place_limit(po2)
    b.cancel_limit(po2)
    assert b.limit_state(po2, NOW) == "gone"


# ---------------- Exness ----------------

def test_exness_limit_order(db):  # noqa: F811
    from tests.test_exness_broker import FakeExness, broker
    fx = FakeExness()

    def orders(req):
        p = req.url.path
        if p.endswith("/orders") and req.method == "POST":
            body = json.loads(req.content)
            if body["type"] != "limit":
                return None
            oid = fx._id()
            fx.orders[oid] = {"order_id": oid, "order_type": "limit", "state": "placed", "direction": body["side"],
                              "instrument": body["instrument"], "price": body["price"], "volume": body["volume"],
                              "stop_loss_price": body["stop_loss_price"], "take_profit_price": body.get("take_profit_price"),
                              "create_time": "x"}
            fx.sent.append(body)
            return fx._ack()
        if "/orders/" in p and req.method == "DELETE":
            fx.orders.pop(p.rsplit("/", 1)[1], None)
            return fx._ack()
        return None

    fx.extra = orders
    b = broker(db, fx)
    po = make_po(db, b.name)
    b.place_limit(po)
    [body] = fx.sent
    assert body["type"] == "limit" and body["price"] == "1.09900" and body["stop_loss_price"] == "1.09700"
    assert body["take_profit_price"] == "1.10400" and body["volume"] == "0.1" and body["instrument"] == "EURUSDm"
    assert po.broker_order_id and b.limit_state(po, NOW) == "pending"
    # fill: the limit order leaves, a position with its stop/target appears
    o = fx.orders.pop(po.broker_order_id)
    pid = fx._id()
    fx.positions[pid] = {"position_id": pid, "direction": "buy", "instrument": "EURUSDm", "volume": "0.1",
                         "initial_volume": "0.1", "open_price": "1.09900", "state": "open",
                         "create_time": datetime.now(timezone.utc).isoformat(), "commission": "-0.70"}
    sl = fx._id()
    fx.orders[sl] = {"order_id": sl, "position_id": pid, "order_type": "sltp", "state": "placed",
                     "stop_loss_price": o["stop_loss_price"], "take_profit_price": o["take_profit_price"], "create_time": "x"}
    assert b.limit_state(po, NOW) == "filled"
    pos = db.get(Position, po.position_id)
    assert pos.broker_trade_id == pid and float(pos.stop) == 1.097 and float(pos.target) == 1.104
    po2 = make_po(db, b.name, coid="fxai-l1-1797000900", entry=1.0980)
    b.place_limit(po2)
    b.cancel_limit(po2)
    assert b.limit_state(po2, NOW) == "gone"


# ---------------- Capital.com ----------------

def test_capital_limit_order(db, monkeypatch):  # noqa: F811
    from app.execution import capital_broker as cb
    from tests.test_capital_broker import EMAIL, KEY, KEY_PASS, MockCapital
    m = MockCapital()
    working, sent = {}, []

    def handle(req):
        path = req.url.path.removeprefix("/api/v1")
        if path.startswith("/workingorders") and req.headers.get("CST") == f"cst{m.logins}":
            if req.method == "POST":
                b = json.loads(req.content)
                sent.append(b)
                did = f"wo-{len(sent)}"
                working[did] = {"workingOrderData": {"dealId": did, "epic": b["epic"], "direction": b["direction"],
                                                     "orderSize": b["size"], "orderLevel": b["level"], "orderType": b["type"],
                                                     "stopLevel": b.get("stopLevel"), "profitLevel": b.get("profitLevel"),
                                                     "goodTillDate": b.get("goodTillDate")}}
                m.confirms[f"r-{did}"] = {"dealStatus": "ACCEPTED", "dealId": did, "affectedDeals": [{"dealId": did}]}
                return httpx.Response(200, json={"dealReference": f"r-{did}"})
            if req.method == "GET":
                return httpx.Response(200, json={"workingOrders": list(working.values())})
            if req.method == "DELETE":
                working.pop(path.rsplit("/", 1)[1], None)
                return httpx.Response(200, json={"dealReference": "del"})
        return m.handle(req)

    cb._sessions.clear()
    monkeypatch.setattr(cb.time, "sleep", lambda s: None)
    b = cb.CapitalBroker(db, {"identifier": EMAIL, "api_key": KEY, "password": KEY_PASS}, "111", "practice",
                         transport=httpx.MockTransport(handle))
    po = make_po(db, b.name)
    b.place_limit(po)
    [o] = sent
    assert o["type"] == "LIMIT" and o["level"] == 1.099 and o["stopLevel"] == 1.097 and o["profitLevel"] == 1.104
    assert o["goodTillDate"] == EXP.strftime("%Y-%m-%dT%H:%M:%S") and o["size"] == 10000
    assert po.broker_order_id == "wo-1" and b.limit_state(po, NOW) == "pending"
    working.pop("wo-1")
    m.positions["deal-9"] = {"position": {"dealId": "deal-9", "size": 10000, "direction": "BUY", "level": 1.099,
                                          "stopLevel": 1.097, "profitLevel": 1.104, "upl": 0.0, "currency": "USD",
                                          "createdDateUTC": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")},
                             "market": {"epic": "EURUSD", "lotSize": 1, "bid": 1.1, "offer": 1.1001}}
    assert b.limit_state(po, NOW) == "filled"
    pos = db.get(Position, po.position_id)
    assert pos.broker_trade_id == "deal-9" and float(pos.entry_price) == 1.099 and float(pos.stop) == 1.097
    po2 = make_po(db, b.name, coid="fxai-l1-1797000900", entry=1.0980)
    b.place_limit(po2)
    b.cancel_limit(po2)
    assert b.limit_state(po2, NOW) == "gone"
    cb._sessions.clear()


# ---------------- MetaTrader (MetaApi) ----------------

def test_metaapi_limit_order(db, monkeypatch):  # noqa: F811
    from app.execution import metaapi_broker as mb
    from tests.test_metaapi_broker import MockMetaApi
    m = MockMetaApi()
    pending, sent = {}, []

    def client(req):
        path = req.url.path.split("/accounts/", 1)[1].split("/", 1)[1]
        if path == "orders":
            return httpx.Response(200, json=list(pending.values()))
        if path == "trade":
            b = json.loads(req.content)
            if b["actionType"] in ("ORDER_TYPE_BUY_LIMIT", "ORDER_TYPE_SELL_LIMIT"):
                sent.append(b)
                oid = str(len(sent) + 40)
                pending[oid] = {"id": oid, "type": b["actionType"], "symbol": b["symbol"], "openPrice": b["openPrice"],
                                "volume": b["volume"], "stopLoss": b["stopLoss"], "takeProfit": b.get("takeProfit"),
                                "clientId": b["clientId"]}
                return httpx.Response(200, json={"numericCode": 10008, "stringCode": "TRADE_RETCODE_PLACED", "orderId": oid})
            if b["actionType"] == "ORDER_CANCEL":
                pending.pop(b["orderId"], None)
                return httpx.Response(200, json={"numericCode": 10009, "stringCode": "TRADE_RETCODE_DONE"})
        return m.client(req)

    monkeypatch.setattr(mb.time, "sleep", lambda s: None)
    b = mb.MetaApiBroker(db, "meta-tok", "acc-1", "london", "practice", "",
                         httpx.MockTransport(lambda r: m.md(r) if r.url.host.startswith("mt-market-data") else client(r)))
    po = make_po(db, b.name)
    b.place_limit(po)
    [o] = sent
    assert o["openPrice"] == 1.099 and o["stopLoss"] == 1.097 and o["takeProfit"] == 1.104 and o["volume"] == 0.1
    assert o["clientId"] == po.client_order_id and o["expiration"]["type"] == "ORDER_TIME_SPECIFIED"
    assert po.broker_order_id == "41" and b.limit_state(po, NOW) == "pending"
    pending.pop("41")
    m.positions["900"] = {"id": "900", "type": "POSITION_TYPE_BUY", "symbol": "EURUSD", "volume": 0.1, "openPrice": 1.099,
                          "stopLoss": 1.097, "takeProfit": 1.104, "time": NOW.isoformat(), "clientId": po.client_order_id,
                          "profit": 0.0, "commission": -0.5}
    assert b.limit_state(po, NOW) == "filled"
    assert db.get(Position, po.position_id).broker_trade_id == "900"
    po2 = make_po(db, b.name, coid="fxai-l1-1797000900")
    b.place_limit(po2)
    b.cancel_limit(po2)
    assert b.limit_state(po2, NOW) == "gone"


# ---------------- cTrader ----------------

def test_ctrader_limit_order(client, auth, db, ct, monkeypatch):  # noqa: F811
    from app.brokers.service import current_broker
    from app.execution import ctrader_broker as cb
    from tests import test_ctrader_broker as T
    pending, sent = {}, []
    real_send = T.Conn.send

    def send(self, raw):
        m = json.loads(raw)
        mid, pt, p = m["clientMsgId"], m["payloadType"], m["payload"]
        if pt == cb.NEW_ORDER and p.get("orderType") == cb.LIMIT:
            sent.append(p)
            oid = 800 + len(sent)
            pending[oid] = {"orderId": oid, "orderType": cb.LIMIT, "limitPrice": p["limitPrice"],
                            "tradeData": {"symbolId": p["symbolId"], "volume": p["volume"], "tradeSide": p["tradeSide"],
                                          "label": p["label"]}}
            return self.reply(mid, cb.EXECUTION_EVENT, {"executionType": cb.ACCEPTED, "order": pending[oid]})
        if pt == cb.CANCEL_ORDER:
            o = pending.pop(p["orderId"])
            return self.reply(mid, cb.EXECUTION_EVENT, {"executionType": cb.CANCELLED, "order": o})
        if pt == cb.RECONCILE:
            return self.reply(mid, cb.RECONCILE_RES, {"position": list(self.srv.positions.values()),
                                                      "order": list(pending.values())})
        return real_send(self, raw)

    monkeypatch.setattr(T.Conn, "send", send)
    r = T.finish(client, auth)
    acc = r.json()["accounts"][0]
    assert client.post("/api/system/broker", headers=auth, json={"broker": "ctrader_practice", "account": acc["id"]}).status_code == 200
    b = current_broker(db)
    po = make_po(db, b.name)
    b.place_limit(po)
    [o] = sent
    assert o["orderType"] == cb.LIMIT and o["limitPrice"] == 1.099 and o["stopLoss"] == 1.097 and o["takeProfit"] == 1.104
    assert o["timeInForce"] == cb.GOOD_TILL_DATE and o["expirationTimestamp"] == int(EXP.timestamp() * 1000)
    assert o["label"] == po.client_order_id and po.broker_order_id == "801" and b.limit_state(po, NOW) == "pending"
    pending.pop(801)
    ct.positions[7100] = {"positionId": 7100, "positionStatus": 1, "price": 1.099, "stopLoss": 1.097, "takeProfit": 1.104,
                          "commission": -100, "moneyDigits": 2, "usedMargin": 1000,
                          "tradeData": {"symbolId": 1, "volume": o["volume"], "tradeSide": cb.BUY, "openTimestamp": 1797000000000,
                                        "label": po.client_order_id, "comment": ""}}
    assert b.limit_state(po, NOW) == "filled"
    assert db.get(Position, po.position_id).broker_trade_id == "7100"
    po2 = make_po(db, b.name, coid="fxai-l1-1797000900")
    b.place_limit(po2)
    b.cancel_limit(po2)
    assert b.limit_state(po2, NOW) == "gone"
    b.close_session()

