"""cTrader through Spotware's Open API: OAuth connect per user, encrypted rotating tokens, verified fills,
volume rounding never adds risk, no double orders, broker-side closes from cTrader's own deals."""
import json
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.core import crypto
from app.core.config import get_settings
from app.db.models import BrokerAccount, Decision, Position
from app.execution import ctrader_broker as cb
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.conftest import make_user
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic

MS = int(NOW.timestamp() * 1000)


class FakeCTrader:
    """An in-memory cTrader server speaking the JSON protocol."""

    def __init__(self):
        self.positions: dict[int, dict] = {}
        self.deals: dict[int, list] = {}
        self.next_id = 7000
        self.orders, self.app_auths, self.refreshes, self.exchanged = [], 0, [], []
        self.valid_access = {"acc-1"}
        self.mode = "fill"  # fill | reject | lost_answer | no_answer
        self.accounts = [{"ctidTraderAccountId": 111, "isLive": False, "traderLogin": 5001, "brokerTitleShort": "Pepperstone"},
                         {"ctidTraderAccountId": 222, "isLive": True, "traderLogin": 5002, "brokerTitleShort": "Pepperstone"}]

    # ---- OAuth over HTTP ----
    def http(self, req: httpx.Request):
        q = {k: v[0] for k, v in parse_qs(req.url.query.decode()).items()}
        assert q["client_id"] == "cid" and q["client_secret"] == "csecret"
        if q["grant_type"] == "authorization_code":
            if q["code"] != "good-code":
                return httpx.Response(400, json={"errorCode": "ACCESS_DENIED", "description": "bad code"})
            self.exchanged.append(q["redirect_uri"])
            return httpx.Response(200, json={"accessToken": "acc-1", "refreshToken": "ref-1", "expiresIn": 2628000})
        if q["grant_type"] == "refresh_token":
            n = len(self.refreshes) + 2
            self.refreshes.append(q["refresh_token"])
            self.valid_access = {f"acc-{n}"}
            return httpx.Response(200, json={"accessToken": f"acc-{n}", "refreshToken": f"ref-{n}", "expiresIn": 2628000})
        return httpx.Response(400, json={"errorCode": "?"})

    def transport(self, url):
        return Conn(self, url)

    def pos_view(self, p):
        return p


class Conn:
    def __init__(self, srv: FakeCTrader, url: str):
        self.srv, self.url, self.out, self.authed = srv, url, [], None

    def close(self):
        pass

    def recv(self, timeout):
        if not self.out:
            raise TimeoutError
        return json.dumps(self.out.pop(0))

    def reply(self, mid, pt, payload):
        self.out.append({"clientMsgId": mid, "payloadType": pt, "payload": payload})

    def send(self, raw):
        m = json.loads(raw)
        s, mid, pt, p = self.srv, m["clientMsgId"], m["payloadType"], m["payload"]
        self.out.append({"payloadType": cb.HEARTBEAT, "payload": {}})  # noise the client must skip
        if pt == cb.APP_AUTH:
            assert p == {"clientId": "cid", "clientSecret": "csecret"}
            s.app_auths += 1
            return self.reply(mid, cb.APP_AUTH_RES, {})
        if pt == cb.ACCOUNTS_BY_TOKEN:
            return self.reply(mid, cb.ACCOUNTS_BY_TOKEN_RES, {"ctidTraderAccount": s.accounts})
        if pt == cb.ACCOUNT_AUTH:
            if p["accessToken"] not in s.valid_access:
                return self.reply(mid, cb.ERROR_RES, {"errorCode": "CH_ACCESS_TOKEN_INVALID", "description": "Invalid token"})
            assert "demo" in self.url
            self.authed = p["ctidTraderAccountId"]
            return self.reply(mid, cb.ACCOUNT_AUTH_RES, {})
        assert self.authed == p["ctidTraderAccountId"]
        if pt == cb.TRADER:
            return self.reply(mid, cb.TRADER_RES, {"trader": {"balance": 1000000, "moneyDigits": 2, "depositAssetId": 15}})
        if pt == cb.ASSET_LIST:
            return self.reply(mid, cb.ASSET_LIST_RES, {"asset": [{"assetId": 15, "name": "USD"}, {"assetId": 1, "name": "EUR"}]})
        if pt == cb.RECONCILE:
            return self.reply(mid, cb.RECONCILE_RES, {"position": list(s.positions.values())})
        if pt == cb.UNREALIZED:
            return self.reply(mid, cb.UNREALIZED_RES, {"moneyDigits": 2, "positionUnrealizedPnL": [
                {"positionId": k, "netUnrealizedPnL": 250} for k in s.positions]})
        if pt == cb.SYMBOLS_LIST:
            return self.reply(mid, cb.SYMBOLS_LIST_RES, {"symbol": [{"symbolId": 1, "symbolName": "EURUSD"},
                                                                    {"symbolId": 2, "symbolName": "GBPUSD"},
                                                                    {"symbolId": 4, "symbolName": "USDJPY"}]})
        if pt == cb.SYMBOL_BY_ID:
            return self.reply(mid, cb.SYMBOL_BY_ID_RES, {"symbol": [{"symbolId": p["symbolId"][0], "digits": 5, "pipPosition": 4,
                                                                     "lotSize": 10000000, "minVolume": 100000,
                                                                     "maxVolume": 10000000000, "stepVolume": 100000}]})
        if pt == cb.NEW_ORDER:
            s.orders.append(p)
            mode, s.mode = s.mode, "fill"
            if mode == "reject":
                return self.reply(mid, cb.ORDER_ERROR_EVENT, {"errorCode": "NOT_ENOUGH_MONEY", "description": "Not enough money"})
            pid = s.next_id
            s.next_id += 1
            buy = p["tradeSide"] == cb.BUY
            price = 1.10014 if buy else 1.09996
            sl = round(price - p["relativeStopLoss"] / 100000 * (1 if buy else -1), 5)
            tp = round(price + p["relativeTakeProfit"] / 100000 * (1 if buy else -1), 5) if p.get("relativeTakeProfit") else None
            pos = {"positionId": pid, "positionStatus": 1, "price": price, "stopLoss": sl, "takeProfit": tp,
                   "commission": -150, "moneyDigits": 2, "usedMargin": 50000,
                   "tradeData": {"symbolId": p["symbolId"], "volume": p["volume"], "tradeSide": p["tradeSide"],
                                 "openTimestamp": MS, "label": p["label"], "comment": p.get("comment", "")}}
            s.positions[pid] = pos
            s.deals[pid] = [{"dealId": 1, "positionId": pid, "volume": p["volume"], "filledVolume": p["volume"],
                             "executionPrice": price, "commission": -150, "moneyDigits": 2, "executionTimestamp": MS}]
            if mode == "no_answer":
                return
            self.reply(mid, cb.EXECUTION_EVENT, {"executionType": 2, "position": {"positionId": pid}})  # accepted first
            if mode == "lost_answer":
                return
            return self.reply(mid, cb.EXECUTION_EVENT, {"executionType": cb.FILLED, "position": pos})
        if pt == cb.CLOSE_POSITION:
            pos = s.positions.pop(p["positionId"])
            s.close(pos, 1.1003, 3000)
            return self.reply(mid, cb.EXECUTION_EVENT, {"executionType": cb.FILLED, "position": pos})
        if pt == cb.DEALS_BY_POSITION:
            ds = [d for d in s.deals.get(p["positionId"], []) if p["fromTimestamp"] <= d["executionTimestamp"] < p["toTimestamp"]]
            return self.reply(mid, cb.DEALS_BY_POSITION_RES, {"deal": ds})
        raise AssertionError(f"unexpected payload {pt}")


def _close(self, pos, price, gross, when_ms=None):
    pid = pos["positionId"]
    self.deals[pid].append({"dealId": 2, "positionId": pid, "volume": pos["tradeData"]["volume"],
                            "filledVolume": pos["tradeData"]["volume"], "executionPrice": price, "commission": -150,
                            "moneyDigits": 2, "executionTimestamp": when_ms or MS + 3_600_000,
                            "closePositionDetail": {"entryPrice": pos["price"], "grossProfit": gross, "swap": -20,
                                                    "commission": -150, "moneyDigits": 2}})


FakeCTrader.close = _close


@pytest.fixture
def ct(monkeypatch):
    srv = FakeCTrader()
    s = get_settings()
    monkeypatch.setattr(s, "ctrader_client_id", "cid")
    monkeypatch.setattr(s, "ctrader_client_secret", "csecret")
    monkeypatch.setattr(s, "app_url", "https://forexai.site")
    monkeypatch.setattr(cb, "WsTransport", srv.transport)
    real_token_call = cb._token_call
    monkeypatch.setattr(cb, "_token_call", lambda method, params, transport=None: real_token_call(method, params, httpx.MockTransport(srv.http)))
    return srv


def state_from(client, auth):
    r = client.get("/api/brokers/ctrader/start", headers=auth)
    assert r.status_code == 200, r.text
    u = urlparse(r.json()["url"])
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert u.netloc == "id.ctrader.com" and q["client_id"] == "cid" and q["scope"] == "trading"
    assert q["redirect_uri"] == "https://forexai.site/settings"
    return q["state"]


def finish(client, auth, code="good-code", state=None):
    return client.post("/api/brokers/ctrader/finish", headers=auth, json={"code": code, "state": state or state_from(client, auth)})


def positions(db):
    db.expire_all()
    return db.scalars(select(Position).order_by(Position.id)).all()


def decisions(db):
    db.expire_all()
    return db.scalars(select(Decision).order_by(Decision.id)).all()


def start(client, auth, db, ct):
    r = finish(client, auth)
    assert r.status_code == 200, r.text
    acc = r.json()["accounts"][0]
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    r2 = client.post("/api/system/broker", headers=auth, json={"broker": "ctrader_practice", "account": acc["id"]})
    assert r2.status_code == 200, r2.text
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 200


def test_hidden_without_app_keys(client, auth):
    assert client.get("/api/brokers", headers=auth).json()["kinds"]["ctrader"] is False
    assert client.get("/api/brokers/ctrader/start", headers=auth).status_code == 403


def test_connect_saves_demo_skips_live_when_off(client, auth, db, ct):
    r = finish(client, auth)
    assert r.status_code == 200, r.text
    d = r.json()
    assert [a["account_id"] for a in d["accounts"]] == ["5001"] and "5002" in d["skipped"][0]
    a = d["accounts"][0]
    assert a["kind"] == "ctrader" and a["broker"] == "ctrader_practice" and a["currency"] == "USD" and a["check_error"] is None
    assert ct.exchanged == ["https://forexai.site/settings"]
    row = db.scalar(select(BrokerAccount))
    tok = json.loads(crypto.decrypt(row.token_encrypted))
    assert tok["access"] == "acc-1" and tok["refresh"] == "ref-1" and "acc-1" not in row.token_encrypted
    assert "acc-1" not in json.dumps(client.get("/api/brokers", headers=auth).json())


def test_bad_state_or_code_is_refused(client, auth, ct):
    other = client.post("/api/auth/login", json={"email": "x@y.com", "password": "nope"})  # noqa: F841
    assert finish(client, auth, state="not-a-real-state-value").status_code == 400
    r = finish(client, auth, code="bad-code")
    assert r.status_code == 502 and "bad code" in r.json()["detail"]
    make_user("bob@example.com", role="user", name="Bob")
    bh = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "bob@example.com", "password": "a-strong-pass-123"}).json()["access_token"]}
    r = client.post("/api/brokers/ctrader/finish", headers=bh, json={"code": "good-code", "state": state_from(client, auth)})
    assert r.status_code == 400 and "another account" in r.json()["detail"]


def test_fill_from_broker_volume_rounded_down(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    run_cycle(db, NOW)
    [p] = positions(db)
    [o] = ct.orders
    assert o["symbolId"] == 1 and o["tradeSide"] == cb.BUY and o["volume"] == 2300000  # 23809 units -> 23000 (step 1000)
    assert o["relativeStopLoss"] == 210 and o["relativeTakeProfit"] == 390 and o["label"].startswith("fxai-")
    assert p.broker == "ctrader_practice" and p.units == 23000 and float(p.entry_price) == pytest.approx(1.10014)
    assert float(p.stop) == pytest.approx(1.09804) and float(p.risk_usd) <= 50 and float(p.cost_usd) == 1.5
    assert "Filled at cTrader demo" in decisions(db)[0].reason
    ov = client.get("/api/trading/overview", headers=auth).json()
    assert ov["account"]["simulated"] is False and "cTrader DEMO" in ov["label"]
    run_cycle(db, NOW + timedelta(minutes=1))
    assert len(ct.orders) == 1 and len(positions(db)) == 1


@pytest.mark.parametrize("mode", ["lost_answer", "no_answer"])
def test_lost_answer_is_found_by_label(client, auth, db, fake, ct, mode, monkeypatch):
    monkeypatch.setattr(cb.Session_, "execute", lambda self, pt, payload, timeout=20.0: _short(self, pt, payload))
    start(client, auth, db, ct)
    ct.mode = mode
    run_cycle(db, NOW)
    [p] = positions(db)
    assert len(ct.orders) == 1 and p.broker_trade_id == "7000" and decisions(db)[-1].outcome == "approved"


_real_execute = cb.Session_.execute


def _short(self, pt, payload):
    return _real_execute(self, pt, payload, timeout=0.05)


def test_rejected_order_opens_nothing(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    ct.mode = "reject"
    run_cycle(db, NOW)
    assert decisions(db)[-1].outcome == "broker_rejected" and "Not enough money" in decisions(db)[-1].reason
    assert positions(db) == []


def test_close_and_broker_side_stop(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    run_cycle(db, NOW)
    pid = positions(db)[0].id
    r = client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200, r.text
    [p] = positions(db)
    assert p.status == "closed" and float(p.exit_price) == 1.1003 and float(p.pnl_usd) == pytest.approx(30 - 0.2 - 3.0)
    fake.last_h1 += timedelta(hours=1)
    run_cycle(db, NOW + timedelta(hours=1))
    p2 = positions(db)[-1]
    bp = ct.positions.pop(int(p2.broker_trade_id))
    ct.close(bp, 1.09804, -4600, MS + 5_400_000)
    run_cycle(db, NOW + timedelta(hours=1, minutes=31))
    p2 = positions(db)[-1]
    assert p2.status == "closed" and p2.exit_reason == "stop (broker)" and float(p2.pnl_usd) == pytest.approx(-46 - 0.2 - 3.0)


def test_expiring_token_is_refreshed_and_saved(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    row = db.scalar(select(BrokerAccount))
    tok = json.loads(crypto.decrypt(row.token_encrypted))
    tok["expires_at"] = int(time.time()) + 3600  # runs out within two days
    row.token_encrypted = crypto.encrypt(json.dumps(tok))
    db.commit()
    run_cycle(db, NOW)
    assert ct.refreshes == ["ref-1"] and len(positions(db)) == 1
    db.expire_all()
    tok = json.loads(crypto.decrypt(db.scalar(select(BrokerAccount)).token_encrypted))
    assert tok["access"] == "acc-2" and tok["refresh"] == "ref-2" and tok["grant"]


def test_rejected_token_is_refreshed_once(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    ct.valid_access = {"acc-other"}  # cTrader no longer accepts the saved token; refreshing gives a good one
    run_cycle(db, NOW)
    assert ct.refreshes == ["ref-1"] and len(positions(db)) == 1


def test_unknown_position_stops_new_trades(client, auth, db, fake, ct):
    start(client, auth, db, ct)
    ct.positions[9] = {"positionId": 9, "price": 1.27, "tradeData": {"symbolId": 2, "volume": 1000000, "tradeSide": 2,
                                                                     "openTimestamp": MS, "label": ""}, "moneyDigits": 2}
    run_cycle(db, NOW)
    s = st.system_state(db)
    assert s.new_trades_enabled is False and "opened outside the platform" in s.reconcile_issues[0] and ct.orders == []
