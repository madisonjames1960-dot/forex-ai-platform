"""OANDA practice broker: verified fills, idempotency, failures, reconciliation, outages, live refused."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import AuditLog, Decision, Position
from app.execution import oanda_broker
from app.execution.oanda_broker import BrokerError, OandaBroker
from app.trading import state as st
from app.trading.cycle import run_cycle
from tests.test_trading import NOW, db, fake, promising_run, allow_unknown_calendar  # noqa: F401
from tests.conftest import automatic


def fmt(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


class MockOanda:
    """A tiny in-memory OANDA practice account. `mode` makes the next order misbehave."""

    def __init__(self):
        self.trades: dict[str, dict] = {}
        self.next_id = 100
        self.mode = "fill"  # fill | cancel | reject | timeout_after_fill | timeout_no_fill | server_error_after_fill
        self.down = False
        self.orders = 0
        self.currency = "USD"
        self.fill_slip = 0.00003  # broker fills a little worse than the quote

    def handler(self, req: httpx.Request):
        if self.down:
            raise httpx.ConnectError("down")
        path = req.url.path.split("/v3/accounts/001", 1)[1]
        if path == "/summary":
            upl = sum(t["unrealizedPL"] for t in self.trades.values() if t["state"] == "OPEN")
            return httpx.Response(200, json={"account": {"currency": self.currency, "balance": "10000.00", "NAV": f"{10000 + upl:.2f}",
                                                         "unrealizedPL": f"{upl:.2f}", "marginUsed": "500", "marginAvailable": "9500",
                                                         "openTradeCount": len(self.open())}})
        if path == "/openTrades":
            return httpx.Response(200, json={"trades": [self.view(t) for t in self.open()]})
        if path.startswith("/trades/") and path.endswith("/close"):
            t = self.find(path.split("/")[2])
            if not t or t["state"] != "OPEN":
                return httpx.Response(404, json={"errorMessage": "TRADE_DOESNT_EXIST"})
            px = 1.1003
            pl = (px - t["price"]) * t["units"]
            t.update(state="CLOSED", averageClosePrice=px, realizedPL=pl, closeTime=fmt(NOW + timedelta(hours=1)))
            return httpx.Response(200, json={"orderFillTransaction": {"price": str(px), "time": t["closeTime"], "pl": str(pl),
                                                                      "tradesClosed": [{"tradeID": t["id"], "realizedPL": str(pl), "financing": "0"}]}})
        if path.startswith("/trades/"):
            t = self.find(path.split("/")[2])
            return httpx.Response(200, json={"trade": self.view(t)}) if t else httpx.Response(404, json={"errorMessage": "not found"})
        if path == "/orders" and req.method == "POST":
            self.orders += 1
            o = json.loads(req.content)["order"]
            mode, self.mode = self.mode, "fill"
            if mode == "reject":
                return httpx.Response(400, json={"errorMessage": "Order units are invalid", "orderRejectTransaction": {}})
            if mode == "cancel":
                return httpx.Response(201, json={"orderCreateTransaction": {}, "orderCancelTransaction": {"reason": "INSUFFICIENT_MARGIN"}})
            if mode == "timeout_no_fill":
                raise httpx.ReadTimeout("slow")
            units = int(o["units"])
            tid = str(self.next_id)
            self.next_id += 1
            price = 1.10010 + self.fill_slip if units > 0 else 1.10000 - self.fill_slip
            self.trades[tid] = {"id": tid, "instrument": o["instrument"], "price": price, "units": units, "state": "OPEN",
                                "openTime": fmt(NOW), "unrealizedPL": 0.0, "cid": o["tradeClientExtensions"]["id"],
                                "comment": o["tradeClientExtensions"].get("comment", ""), "sl": o["stopLossOnFill"]["price"],
                                "tp": (o.get("takeProfitOnFill") or {}).get("price")}
            if mode == "timeout_after_fill":
                raise httpx.ReadTimeout("filled but the answer was lost")
            if mode == "server_error_after_fill":
                return httpx.Response(503, json={"errorMessage": "busy"})
            return httpx.Response(201, json={"orderFillTransaction": {"price": str(price), "time": fmt(NOW), "halfSpreadCost": "1.25",
                                                                      "tradeOpened": {"tradeID": tid, "units": str(units), "price": str(price)}}})
        return httpx.Response(404, json={"errorMessage": f"unexpected {req.method} {path}"})

    def open(self):
        return [t for t in self.trades.values() if t["state"] == "OPEN"]

    def find(self, spec):
        if spec.startswith("@"):
            return next((t for t in self.trades.values() if t["cid"] == spec[1:]), None)
        return self.trades.get(spec)

    def view(self, t):
        v = {"id": t["id"], "instrument": t["instrument"], "price": f"{t['price']:.5f}", "currentUnits": str(t["units"]) if t["state"] == "OPEN" else "0",
             "initialUnits": str(t["units"]), "state": t["state"], "openTime": t["openTime"], "unrealizedPL": str(t["unrealizedPL"]),
             "clientExtensions": {"id": t["cid"], "comment": t["comment"]} if t["cid"] else {},
             "stopLossOrder": {"price": t["sl"]} if t["sl"] else None, "takeProfitOrder": {"price": t["tp"]} if t["tp"] else None}
        if t["state"] == "CLOSED":
            v |= {"averageClosePrice": str(t["averageClosePrice"]), "realizedPL": str(t["realizedPL"]), "financing": "0", "closeTime": t["closeTime"]}
        return v


@pytest.fixture
def oanda(monkeypatch):
    m = MockOanda()
    real_init = OandaBroker.__init__

    def init(self, db, token, account_id, environment="practice", transport=None, timeout=10.0):
        real_init(self, db, "tok", "001", environment, httpx.MockTransport(m.handler), timeout)

    monkeypatch.setattr(OandaBroker, "__init__", init)
    s = get_settings()
    monkeypatch.setattr(s, "oanda_api_token", "tok")
    monkeypatch.setattr(s, "oanda_account_id", "001")
    return m


def start_oanda(client, auth, db):
    promising_run(db)
    assert client.post("/api/trading/deployments", headers=auth, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, auth)
    r = client.post("/api/system/broker", headers=auth, json={"broker": "oanda_practice"})
    assert r.status_code == 200, r.text
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    assert client.post("/api/system/new-trades", headers=auth, json={"on": True}).status_code == 200


def decisions(db):
    db.expire_all()
    return db.scalars(select(Decision).order_by(Decision.id)).all()


def positions(db):
    db.expire_all()
    return db.scalars(select(Position).order_by(Position.id)).all()


def test_fill_is_recorded_from_broker_not_from_request(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    run_cycle(db, NOW)
    [p] = positions(db)
    assert not p.simulated and p.broker == "oanda_practice" and p.broker_trade_id == "100"
    assert float(p.entry_price) == pytest.approx(1.10013)  # OANDA's fill price, worse than the 1.10010 quote
    assert p.client_order_id.startswith("fxai-") and float(p.cost_usd) == 1.25
    assert decisions(db)[0].outcome == "approved" and "OANDA demo" in decisions(db)[0].reason
    assert oanda.trades["100"]["sl"] == "1.09800" and oanda.trades["100"]["tp"] == "1.10400"  # stop/target held by OANDA


def test_same_bar_and_restart_never_send_twice(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    run_cycle(db, NOW)
    run_cycle(db, NOW + timedelta(minutes=1))
    assert oanda.orders == 1 and len(positions(db)) == 1


def test_cancelled_and_rejected_orders_open_nothing(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    oanda.mode = "cancel"
    run_cycle(db, NOW)
    d = decisions(db)[-1]
    assert d.outcome == "broker_rejected" and "INSUFFICIENT_MARGIN" in d.reason and positions(db) == []
    fake.last_h1 += timedelta(hours=1)
    oanda.mode = "reject"
    run_cycle(db, NOW + timedelta(hours=1))
    assert decisions(db)[-1].outcome == "broker_rejected" and "invalid" in decisions(db)[-1].reason and positions(db) == []


@pytest.mark.parametrize("mode", ["timeout_after_fill", "server_error_after_fill"])
def test_lost_answer_after_fill_is_found_by_client_id(client, auth, db, fake, oanda, mode):
    start_oanda(client, auth, db)
    oanda.mode = mode
    run_cycle(db, NOW)
    [p] = positions(db)
    assert p.broker_trade_id == "100" and oanda.orders == 1
    assert decisions(db)[-1].outcome == "approved"


def test_timeout_without_fill_is_unverified_then_nothing(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    oanda.mode = "timeout_no_fill"
    run_cycle(db, NOW)
    assert decisions(db)[-1].outcome == "unverified" and positions(db) == []
    run_cycle(db, NOW + timedelta(minutes=1))  # same bar: not resent
    assert oanda.orders == 1


def test_crash_after_send_is_adopted_by_reconciliation(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    # The order reached OANDA but the platform died before saving anything:
    oanda.trades["555"] = {"id": "555", "instrument": "EUR_USD", "price": 1.1001, "units": 20000, "state": "OPEN", "openTime": fmt(NOW),
                           "unrealizedPL": 0.0, "cid": "fxai-1-1765890000", "comment": "always v1.0", "sl": "1.09800", "tp": "1.10400"}
    run_cycle(db, NOW)
    adopted = [p for p in positions(db) if p.broker_trade_id == "555"]
    assert adopted and adopted[0].strategy == "always" and float(adopted[0].stop) == 1.098
    assert st.system_state(db).reconcile_issues == []


def test_broker_side_stop_is_recorded_with_broker_pnl(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    run_cycle(db, NOW)
    t = oanda.trades["100"]
    t.update(state="CLOSED", averageClosePrice=1.09800, realizedPL=-43.0, closeTime=fmt(NOW + timedelta(minutes=40)))
    run_cycle(db, NOW + timedelta(minutes=41))
    [p] = positions(db)
    assert p.status == "closed" and p.exit_reason == "stop (broker)" and float(p.pnl_usd) == -43.0
    assert float(p.exit_price) == pytest.approx(1.098)


def test_unknown_trade_stops_new_trades_and_alerts(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    oanda.trades["900"] = {"id": "900", "instrument": "GBP_USD", "price": 1.27, "units": -5000, "state": "OPEN", "openTime": fmt(NOW),
                           "unrealizedPL": 0.0, "cid": "", "comment": "", "sl": None, "tp": None}
    run_cycle(db, NOW)
    s = st.system_state(db)
    assert s.new_trades_enabled is False and "opened outside the platform" in s.reconcile_issues[0]
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "reconcile.mismatch")) == 1
    assert decisions(db)[-1].outcome == "rejected" and "New trades" in decisions(db)[-1].reason


def test_broker_outage_blocks_new_trades(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    oanda.down = True
    out = run_cycle(db, NOW)
    assert any("Broker" in n for n in out["notes"])
    d = decisions(db)[-1]
    assert d.outcome == "rejected" and any(c["name"] == "Broker" and not c["passed"] for c in d.checks)
    assert oanda.orders == 0 and st.system_state(db).broker_error


def test_manual_close_uses_broker_price(client, auth, db, fake, oanda):
    start_oanda(client, auth, db)
    run_cycle(db, NOW)
    pid = positions(db)[0].id
    r = client.post(f"/api/trading/positions/{pid}/close", headers=auth, json={"confirm": True})
    assert r.status_code == 200
    [p] = positions(db)
    assert p.status == "closed" and float(p.exit_price) == 1.1003 and oanda.trades["100"]["state"] == "CLOSED"
    ov = client.get("/api/trading/overview", headers=auth).json()
    assert ov["broker"]["name"] == "oanda_practice" and "DEMO" in ov["label"] and ov["account"]["simulated"] is False


def test_broker_switch_guards(client, auth, db, fake, oanda, monkeypatch):
    oanda.currency = "EUR"
    assert client.post("/api/system/broker", headers=auth, json={"broker": "oanda_practice"}).status_code == 409
    oanda.currency = "USD"
    oanda.trades["7"] = {"id": "7", "instrument": "EUR_USD", "price": 1.1, "units": 1000, "state": "OPEN", "openTime": fmt(NOW),
                         "unrealizedPL": 0.0, "cid": "", "comment": "", "sl": None, "tp": None}
    r = client.post("/api/system/broker", headers=auth, json={"broker": "oanda_practice"})
    assert r.status_code == 409 and "not made by this platform" in r.json()["detail"]
    monkeypatch.setattr(get_settings(), "oanda_environment", "live")
    assert client.post("/api/system/broker", headers=auth, json={"broker": "oanda_practice"}).status_code == 403
    r = client.post("/api/system/broker", headers=auth, json={"broker": "oanda_live"})
    assert r.status_code == 403 and "Real-money" in r.json()["detail"]  # off unless the server switch is on


def test_live_environment_refused_by_adapter(db):
    with pytest.raises(BrokerError, match="PRACTICE"):
        OandaBroker(db, "t", "a", "live")


def test_price_format():
    assert oanda_broker.price_str("EUR_USD", 1.234567) == "1.23457"
    assert oanda_broker.price_str("USD_JPY", 150.12345) == "150.123"
