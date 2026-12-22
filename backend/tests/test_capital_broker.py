"""Capital.com with the user's own API key: connect and store the details encrypted, verified fills, size
rounded down, never two orders for one signal (Capital.com has no client order id), closes from its history,
session reuse, real money only with the same unlock as every other broker."""
import json
from decimal import Decimal
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select, text

from app.core import crypto
from app.core.config import get_settings
from app.db.models import BrokerAccount, Decision, Position
from app.execution import capital_broker as cb
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic

EMAIL, KEY, KEY_PASS = "trader@example.com", "AbCdEf1234567890", "Key-Pass-555"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


class MockCapital:
    def __init__(self):
        self.positions: dict[str, dict] = {}
        self.confirms: dict[str, dict] = {}
        self.activity: dict[str, list] = {}
        self.transactions: list[dict] = []
        self.orders, self.deleted, self.amended = [], [], []
        self.logins = 0
        self.next_id = 1
        self.mode = "fill"  # fill | timeout_after_fill | timeout_no_fill | reject | server_error_after_fill
        self.expire_once = False
        self.offered = {"EURUSD", "GBPUSD", "USDJPY", "GOLD", "SILVER"}
        self.current = "111"
        self.price_calls = []

    def market(self, epic):
        gold = epic in ("GOLD", "SILVER")
        return {"instrument": {"epic": epic, "lotSize": 1, "currency": "USD", "marginFactor": 5 if gold else 3.33,
                               "marginFactorUnit": "PERCENTAGE"},
                "dealingRules": {"minDealSize": {"unit": "POINTS", "value": 1 if gold else 1000},
                                 "maxDealSize": {"unit": "POINTS", "value": 1000000},
                                 "minSizeIncrement": {"unit": "POINTS", "value": 0.01 if gold else 100}},
                "snapshot": {"marketStatus": "TRADEABLE", "bid": 1.1, "offer": 1.1001, "decimalPlacesFactor": 2 if gold else 5}}

    def handle(self, req: httpx.Request):
        path = req.url.path.removeprefix("/api/v1")
        if path == "/session" and req.method == "POST":
            b = json.loads(req.content)
            if req.headers.get("X-CAP-API-KEY") != KEY or b["identifier"] != EMAIL or b["password"] != KEY_PASS:
                return httpx.Response(401, json={"errorCode": "error.invalid.details"})
            self.logins += 1
            self.current = "111"
            return httpx.Response(200, headers={"CST": f"cst{self.logins}", "X-SECURITY-TOKEN": f"xst{self.logins}"},
                                  json={"currentAccountId": "111", "accounts": [{"accountId": "111"}, {"accountId": "222"}]})
        if req.headers.get("CST") != f"cst{self.logins}":
            return httpx.Response(401, json={"errorCode": "error.invalid.session.token"})
        if self.expire_once:
            self.expire_once = False
            self.logins += 1000  # the old session no longer works
            return httpx.Response(401, json={"errorCode": "error.invalid.session.token"})
        if path == "/session" and req.method == "PUT":
            self.current = json.loads(req.content)["accountId"]
            return httpx.Response(200, json={"dealingEnabled": True})
        if path == "/accounts":
            upl = sum(p["position"]["upl"] for p in self.positions.values())
            return httpx.Response(200, json={"accounts": [
                {"accountId": "111", "currency": "USD", "preferred": True,
                 "balance": {"balance": 10000, "deposit": 100, "profitLoss": upl, "available": 9900}},
                {"accountId": "222", "currency": "EUR", "preferred": False,
                 "balance": {"balance": 500, "deposit": 0, "profitLoss": 0, "available": 500}}]})
        if path == "/markets":
            epics = req.url.params.get("epics", "").split(",")
            now_s = iso(datetime.now(timezone.utc))
            return httpx.Response(200, json={"markets": [{"epic": e, "marketStatus": "TRADEABLE", "bid": 2650.1 if e == "GOLD" else 1.1,
                                                          "offer": 2650.4 if e == "GOLD" else 1.1001, "updateTimeUTC": now_s}
                                                         for e in epics if e in self.offered]})
        if path.startswith("/prices/"):
            self.price_calls.append(dict(req.url.params))
            start = datetime(2026, 12, 1, tzinfo=timezone.utc)
            rows = []
            for k in range(30):
                t = start + timedelta(hours=k)
                rows.append({"snapshotTimeUTC": iso(t), "openPrice": {"bid": 2650 + k, "ask": 2650.4 + k},
                             "highPrice": {"bid": 2652 + k, "ask": 2652.4 + k}, "lowPrice": {"bid": 2649 + k, "ask": 2649.4 + k},
                             "closePrice": {"bid": 2651 + k, "ask": 2651.4 + k}, "lastTradedVolume": 10})
            frm = req.url.params.get("from")
            if frm:
                rows = [r for r in rows if r["snapshotTimeUTC"] >= frm and r["snapshotTimeUTC"] <= req.url.params["to"]]
            return httpx.Response(200, json={"prices": rows[-int(req.url.params.get("max", 10)):]})
        if path.startswith("/markets/"):
            epic = path.rsplit("/", 1)[1]
            return httpx.Response(200, json=self.market(epic)) if epic in self.offered else httpx.Response(404, json={"errorCode": "error.not-found.epic"})
        if path == "/positions" and req.method == "GET":
            return httpx.Response(200, json={"positions": list(self.positions.values())})
        if path.startswith("/positions/") and req.method == "GET":
            p = self.positions.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=p) if p else httpx.Response(404, json={"errorCode": "error.not-found.dealId"})
        if path == "/positions" and req.method == "POST":
            b = json.loads(req.content)
            self.orders.append(b)
            mode, self.mode = self.mode, "fill"
            if mode == "timeout_no_fill":
                raise httpx.ReadTimeout("slow")
            ref = f"o_{len(self.orders)}"
            if mode == "reject":
                self.confirms[ref] = {"dealStatus": "REJECTED", "reason": "INSUFFICIENT_FUNDS", "dealReference": ref}
                return httpx.Response(200, json={"dealReference": ref})
            did = f"deal-{self.next_id}"
            self.next_id += 1
            buy = b["direction"] == "BUY"
            self.positions[did] = {"position": {"dealId": did, "dealReference": ref, "size": b["size"], "direction": b["direction"],
                                                "level": 1.10014 if buy else 1.09996, "stopLevel": b.get("stopLevel"),
                                                "profitLevel": b.get("profitLevel"), "upl": 0.0, "currency": "USD",
                                                "createdDateUTC": iso(NOW)},
                                   "market": {"epic": b["epic"], "lotSize": 1, "bid": 1.1, "offer": 1.1001}}
            self.confirms[ref] = {"dealStatus": "ACCEPTED", "status": "OPEN", "dealId": did, "dealReference": ref,
                                  "affectedDeals": [{"dealId": did, "status": "OPENED"}]}
            self.activity[did] = [{"dateUTC": iso(NOW), "dealId": did, "type": "POSITION", "status": "ACCEPTED",
                                   "details": {"level": 1.10014, "size": b["size"]}}]
            if mode == "timeout_after_fill":
                raise httpx.ReadTimeout("lost")
            if mode == "server_error_after_fill":
                return httpx.Response(502, json={"errorCode": "gateway"})
            return httpx.Response(200, json={"dealReference": ref})
        if path.startswith("/confirms/"):
            c = self.confirms.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=c) if c else httpx.Response(404, json={"errorCode": "error.not-found"})
        if path.startswith("/positions/") and req.method == "PUT":
            did = path.rsplit("/", 1)[1]
            self.amended.append((did, json.loads(req.content)))
            self.positions[did]["position"]["stopLevel"] = json.loads(req.content)["stopLevel"]
            return httpx.Response(200, json={"dealReference": "p_amend"})
        if path.startswith("/positions/") and req.method == "DELETE":
            did = path.rsplit("/", 1)[1]
            p = self.positions.pop(did, None)
            if not p:
                return httpx.Response(404, json={"errorCode": "error.not-found.dealId"})
            self.deleted.append(did)
            self.close_at(did, 1.1003, 30.0, NOW + timedelta(minutes=30))
            self.confirms["p_close"] = {"dealStatus": "ACCEPTED", "dealId": did}
            return httpx.Response(200, json={"dealReference": "p_close"})
        if path == "/history/activity":
            return httpx.Response(200, json={"activities": self.activity.get(req.url.params.get("dealId"), [])})
        if path == "/history/transactions":
            return httpx.Response(200, json={"transactions": self.transactions})
        return httpx.Response(404, json={"errorCode": f"unexpected {req.method} {path}"})

    def close_at(self, did, level, profit, when):
        self.activity[did].append({"dateUTC": iso(when), "dealId": did, "type": "POSITION", "status": "ACCEPTED",
                                   "details": {"level": level}})
        self.transactions.append({"dateUtc": iso(when), "transactionType": "TRADE", "reference": did, "size": profit,
                                  "currency": "USD"})


@pytest.fixture
def cap(monkeypatch):
    m = MockCapital()
    cb._sessions.clear()
    real = cb.CapitalBroker.__init__

    def init(self, db, creds, account_id, environment="practice", transport=None, timeout=15.0, allow_live=False):
        real(self, db, creds, account_id, environment, httpx.MockTransport(m.handle), timeout, allow_live)

    monkeypatch.setattr(cb.CapitalBroker, "__init__", init)
    monkeypatch.setattr(cb.time, "sleep", lambda s: None)
    yield m
    cb._sessions.clear()


def connect(client, auth, **kw):
    body = {"environment": "practice", "identifier": EMAIL, "api_key": KEY, "password": KEY_PASS, "account_id": "",
            "label": ""} | kw
    return client.post("/api/brokers/capital", headers=auth, json=body)


def start(client, auth, db):
    r = connect(client, auth)
    assert r.status_code == 201, r.text
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    r2 = client.post("/api/system/broker", headers=auth, json={"broker": "capital_practice", "account": r.json()["id"]})
    assert r2.status_code == 200, r2.text
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 200
    return r.json()


def positions(db):
    db.expire_all()
    return db.scalars(select(Position).order_by(Position.id)).all()


def decisions(db):
    db.expire_all()
    return db.scalars(select(Decision).order_by(Decision.id)).all()


def test_capital_is_offered_without_platform_keys(client, auth):
    d = client.get("/api/brokers", headers=auth).json()
    assert d["kinds"]["capital"] is True and d["kinds"]["oanda"] is True


def test_connect_stores_details_encrypted_only(client, auth, db, cap):
    r = connect(client, auth, label="My CC demo")
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["kind"] == "capital" and a["broker"] == "capital_practice" and a["account_id"] == "111"
    assert a["currency"] == "USD" and a["label"] == "My CC demo" and a["detail"].endswith("7890")
    row = db.scalar(select(BrokerAccount))
    assert json.loads(crypto.decrypt(row.token_encrypted)) == {"identifier": EMAIL, "api_key": KEY, "password": KEY_PASS}
    dump = db.execute(text("SELECT row_to_json(b)::text FROM broker_accounts b")).scalar()
    assert KEY_PASS not in dump and KEY not in dump and EMAIL not in dump
    listing = json.dumps(client.get("/api/brokers", headers=auth).json())
    assert KEY_PASS not in listing and KEY not in listing


def test_connect_errors(client, auth, cap):
    r = connect(client, auth, password="wrong")
    assert r.status_code == 400 and "refused the login" in r.json()["detail"]
    assert connect(client, auth, identifier="not-an-email").status_code == 400
    assert connect(client, auth, api_key="bad key!!").status_code in (400, 422)
    r = connect(client, auth, account_id="999")
    assert r.status_code == 400 and "isn't on this Capital.com login" in r.json()["detail"]
    r = connect(client, auth, account_id="222")  # a EUR account
    assert r.status_code == 409 and "USD" in r.json()["detail"]
    assert connect(client, auth, environment="live").status_code == 403  # real money is off on this server


def test_fill_from_broker_with_size_rounded_down(client, auth, db, fake, cap):
    start(client, auth, db)
    logins = cap.logins
    run_cycle(db, NOW)
    [p] = positions(db)
    [o] = cap.orders
    assert o["epic"] == "EURUSD" and o["direction"] == "BUY" and o["size"] == 23800  # 23809 units -> step 100
    assert o["stopLevel"] == 1.098 and o["profitLevel"] == 1.104 and o["guaranteedStop"] is False
    assert p.broker == "capital_practice" and p.broker_trade_id == "deal-1" and p.units == 23800
    assert float(p.entry_price) == pytest.approx(1.10014) and float(p.risk_usd) <= 50.0
    run_cycle(db, NOW + timedelta(minutes=1))
    assert len(cap.orders) == 1 and len(positions(db)) == 1  # never sent twice
    assert cap.logins == logins  # the session is reused, not a new sign-in for every call


def test_lost_answer_after_fill_is_found_not_resent(client, auth, db, fake, cap):
    start(client, auth, db)
    cap.mode = "timeout_after_fill"
    run_cycle(db, NOW)
    [p] = positions(db)
    assert len(cap.orders) == 1 and p.broker_trade_id == "deal-1" and decisions(db)[-1].outcome == "approved"


def test_server_error_after_fill_is_found_not_resent(client, auth, db, fake, cap):
    start(client, auth, db)
    cap.mode = "server_error_after_fill"
    run_cycle(db, NOW)
    assert len(cap.orders) == 1 and len(positions(db)) == 1


def test_crash_after_send_is_adopted_on_retry(client, auth, db, fake, cap):
    """The order reached Capital.com but the app stopped before recording it: the same signal must not send again."""
    start(client, auth, db)
    cap.mode = "timeout_no_fill"
    run_cycle(db, NOW)  # nothing filled, decision unverified
    assert positions(db) == [] and decisions(db)[-1].outcome == "unverified"
    from app.brokers import service as svc
    b = svc.broker_for_account(db, db.scalar(select(BrokerAccount)))
    meta = {"strategy": "always", "version": "1.0"}
    quote = {"bid": 1.1, "ask": 1.1001}
    cap.mode = "timeout_after_fill"  # it fills this time but the answer is lost
    coid = f"fxai-1-{int((NOW - timedelta(hours=1)).timestamp())}"
    p1 = b.open(client_order_id=coid, instrument="EUR_USD", direction=1, units=23809, stop=1.098, target=1.104,
                quote=quote, meta=meta, now=NOW)
    p2 = b.open(client_order_id=coid, instrument="EUR_USD", direction=1, units=23809, stop=1.098, target=1.104,
                quote=quote, meta=meta, now=NOW)
    assert p1.id == p2.id and len(cap.orders) == 2  # the first (lost, unfilled) and one real fill, never a third


def test_rejected_order(client, auth, db, fake, cap):
    start(client, auth, db)
    cap.mode = "reject"
    run_cycle(db, NOW)
    assert decisions(db)[-1].outcome == "broker_rejected" and "INSUFFICIENT_FUNDS" in decisions(db)[-1].reason
    assert positions(db) == []


def test_session_expiry_signs_in_again_once(client, auth, db, fake, cap):
    start(client, auth, db)
    cap.expire_once = True
    run_cycle(db, NOW)
    assert len(positions(db)) == 1 and len(cap.orders) == 1


def test_manual_close_and_broker_side_stop(client, auth, db, fake, cap):
    start(client, auth, db)
    run_cycle(db, NOW)
    pid = positions(db)[0].id
    r = client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200, r.text
    [p] = positions(db)
    assert p.status == "closed" and float(p.exit_price) == 1.1003 and float(p.pnl_usd) == pytest.approx(30.0)
    fake.last_h1 += timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=1))
    p2 = positions(db)[-1]
    cap.positions.pop(p2.broker_trade_id)  # Capital.com's stop closed it
    cap.close_at(p2.broker_trade_id, 1.098, -46.0, NOW + timedelta(hours=1, minutes=30))
    run_cycle(db, NOW + timedelta(hours=1, minutes=31))
    p2 = positions(db)[-1]
    assert p2.status == "closed" and p2.exit_reason == "stop (broker)" and float(p2.pnl_usd) == pytest.approx(-46.0)


def test_unknown_position_stops_new_trades(client, auth, db, fake, cap):
    start(client, auth, db)
    cap.positions["x9"] = {"position": {"dealId": "x9", "size": 1000, "direction": "SELL", "level": 1.27, "upl": 0,
                                        "createdDateUTC": iso(NOW - timedelta(days=3))},
                           "market": {"epic": "GBPUSD", "lotSize": 1}}
    run_cycle(db, NOW)
    s = st.system_state(db)
    assert s.new_trades_enabled is False and "opened outside the platform" in s.reconcile_issues[0]
    assert cap.orders == []


def test_specs_gold_and_silver(client, auth, db, cap):
    a = connect(client, auth).json()
    from app.brokers import service as svc
    b = svc.broker_for_account(db, db.get(BrokerAccount, a["id"]))
    sp = b.instrument_specs(["EUR_USD", "XAU_USD", "XAG_USD", "USD_ZAR"])
    assert sp["XAU_USD"]["available"] and sp["XAU_USD"]["broker_symbol"] == "GOLD" and sp["XAU_USD"]["min_units"] == 1.0
    assert sp["XAG_USD"]["broker_symbol"] == "SILVER" and sp["EUR_USD"]["min_units"] == 1000 and sp["EUR_USD"]["unit_step"] == 100
    assert sp["USD_ZAR"]["available"] is False
    assert b.size_for("XAU_USD", 3) == 3 and b.size_for("EUR_USD", 999) == 0.0


def test_move_stop_keeps_target(client, auth, db, fake, cap):
    start(client, auth, db)
    run_cycle(db, NOW)
    [p] = positions(db)
    from app.brokers import service as svc
    b = svc.broker_for_account(db, db.scalar(select(BrokerAccount)))
    b.move_stop(p, 1.0995)
    did, body = cap.amended[-1]
    assert did == p.broker_trade_id and body["stopLevel"] == 1.0995 and body["profitLevel"] == 1.104
    assert b.close_part(p, 1000, 1.101, NOW) == 0.0 and cap.deleted == []  # partial closes aren't offered: kept whole


def test_live_needs_server_switch_and_unlock(client, auth, db, cap, monkeypatch):
    with pytest.raises(cb.BrokerError):
        cb.CapitalBroker(db, {"identifier": EMAIL, "api_key": KEY, "password": KEY_PASS}, "111", "live")
    monkeypatch.setattr(get_settings(), "live_trading_enabled", True)
    a = connect(client, auth, environment="live").json()
    assert a["broker"] == "capital_live"
    r = client.post("/api/system/broker", headers=auth, json={"broker": "capital_live", "account": a["id"]})
    assert r.status_code == 403 and "Turn it on" in r.json()["detail"]
    r = client.post("/api/system/broker", headers=auth, json={"broker": "capital_practice", "account": a["id"]})
    assert r.status_code == 409


def test_gold_uses_capital_prices_when_the_data_account_has_none(client, auth, db, fake, cap):
    """Each account uses its own broker's prices for what the platform's OANDA data account doesn't offer."""
    a = start(client, auth, db)
    assert client.post("/api/market/catalogue/refresh", headers=auth).status_code == 200
    rows = {x["instrument"]: x for x in client.get("/api/market/catalogue", headers=auth).json()["instruments"]}
    assert rows["XAU_USD"]["priced"] is True and rows["XAU_USD"]["price_source"] == "broker"
    assert rows["EUR_USD"]["price_source"] == "data"  # what the data account prices keeps its source
    assert rows["USD_ZAR"]["status"] == "no_prices"  # neither offers it
    client.put("/api/market/catalogue", headers=auth, json={"enabled": ["EUR_USD", "XAU_USD"]})
    prices = {p["instrument"]: p for p in client.get("/api/market/prices", headers=auth).json()["prices"]}
    assert prices["XAU_USD"]["bid"] == 2650.1 and prices["XAU_USD"]["source"] == "Capital.com"
    assert prices["EUR_USD"]["bid"] == pytest.approx(fake.bid)  # still from the data account
    names = [x["instrument"] for x in client.get("/api/market/instruments", headers=auth).json()["instruments"]]
    assert names == ["EUR_USD", "XAU_USD"]
    from app.market_data import service
    c = service.get_candles(db, "XAU_USD", "H1", 10)
    assert c["live"] and c["source"] == "capital_practice" and len(c["candles"]) == 10 and c["candles"][-1]["open"] == 2650.2 + 29
    # paper trading still borrows gold prices from the connected Capital.com account (prices only, no orders)
    assert client.post("/api/system/new-trades", headers=auth, json={"on": False}).status_code == 200
    assert client.post("/api/system/broker", headers=auth, json={"broker": "paper"}).status_code == 200
    service.clear_quote_cache()
    prices = {p["instrument"]: p for p in client.get("/api/market/prices", headers=auth).json()["prices"]}
    assert prices["XAU_USD"]["source"] == "Capital.com"
    assert a["id"]


def test_lab_history_for_gold_comes_from_capital(client, auth, db, fake, cap):
    start(client, auth, db)
    from app.lab import history
    from app.market_data import service
    from app.db.models import Candle

    class Ctx:
        partial = {}

        def progress(self, *a):
            pass
    service.clear_quote_cache()
    out = history.sync(Ctx(), db, ["XAU_USD"], "H1", 0.5)
    n = db.scalar(text("SELECT count(*) FROM candles WHERE instrument = 'XAU_USD' AND source = 'capital_practice'"))
    assert out["saved"]["XAU_USD"] == n and n >= 29 and all("from" in c for c in cap.price_calls)
    assert float(db.scalar(select(Candle).where(Candle.instrument == "XAU_USD").order_by(Candle.time)).spread) == pytest.approx(0.4)
