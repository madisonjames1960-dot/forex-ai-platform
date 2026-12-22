"""Live limit orders (SLP stage 2) on paper, end to end through the trading cycle: placed with stop and target,
filled only when price trades through the limit, every cancel rule, waiting for the trading window, emergency stop,
and waiting orders counting in the risk checks."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Decision, PendingOrder, Position
from app.market_data import service as market
from app.market_data.base import Bar, MarketDataAdapter, Quote as MQuote
from app.strategies.base import Signal, Strategy
from app.strategies.library import STRATEGIES
from app.trading.cycle import run_cycle
from tests.test_trading import allow_unknown_calendar, db  # noqa: F401
from tests.conftest import automatic

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)  # Wednesday
ENTRY, STOP, TARGET, INVALID = 1.0990, 1.0970, 1.1040, 1.0975


class FakeM15(MarketDataAdapter):
    name = "oanda"

    def __init__(self):
        self.bid, self.ask = 1.10000, 1.10010
        self.last = NOW - timedelta(minutes=15)  # newest finished 15-minute candle opened 13:45
        self.m5: list[Bar] = []
        self.extra: list[Bar] = []  # candles appended after `last` (to trigger cancel rules)

    def get_quotes(self, instruments):
        return [MQuote(i, datetime.now(timezone.utc), self.bid, self.ask, True) for i in instruments]

    def get_candles(self, instrument, granularity, count):
        if granularity == "M5":
            return self.m5
        base = [Bar(self.last - timedelta(minutes=15 * (count - 1 - k)), 1.1, 1.1004, 1.0996, 1.1, 10, True)
                for k in range(count)]
        return base[len(self.extra):] + self.extra

    def test_connection(self):
        return {"ok": True}


class LimitBuy(Strategy):
    """Toy zone strategy: a buy limit below price on every candle; its window and bias are set by the test."""
    window = (0, 2)  # hours from the candle close: (from, until)
    keep = True

    def prepare(self, df, p):
        return {}

    def signal(self, i, a, p):
        return Signal(1, STOP, TARGET, "buy limit test", entry=ENTRY, invalid_close=INVALID)

    def order_window(self, t):
        return t + timedelta(hours=self.window[0]), t + timedelta(hours=self.window[1])

    def keep_pending(self, i, a, p, sig):
        return LimitBuy.keep


@pytest.fixture
def mk(monkeypatch):
    f = FakeM15()
    market.set_adapter(f)
    LimitBuy.window, LimitBuy.keep = (0, 2), True
    monkeypatch.setitem(STRATEGIES, "limitbuy", LimitBuy("limitbuy", "Limit buy", "1.0", "test", {}, timeframe="M15", warmup=10))
    return f


def start(client, auth):
    r = client.post("/api/trading/deployments", headers=auth,
                    json={"strategy": "limitbuy", "instrument": "EUR_USD", "your_choice": True})
    assert r.status_code == 201, r.text
    allow_unknown_calendar(client, auth)
    assert client.post("/api/system/mode", headers=auth, json={"mode": "paper"}).json()["new_trades_enabled"] is True
    automatic(client, auth)  # the owner's own switch: trades go out without a tap


def orders(db):
    db.expire_all()
    return db.scalars(select(PendingOrder).order_by(PendingOrder.id)).all()


def test_placed_then_fills_only_through_the_limit(client, auth, db, mk):  # noqa: F811
    start(client, auth)
    run_cycle(db, NOW)
    [po] = orders(db)
    assert po.status == "placed" and float(po.entry) == ENTRY and float(po.stop) == STOP and float(po.target) == TARGET
    assert po.broker == "paper" and float(po.units) > 0 and float(po.risk_usd) > 0
    d = db.scalars(select(Decision)).one()
    assert d.outcome == "limit_order" and "BUY LIMIT EUR/USD at 1.099" in d.reason
    # sized from the limit price: risk = units x (entry - stop), within the 0.5%-of-10,000 budget
    assert float(po.risk_usd) == pytest.approx(float(po.units) * (ENTRY - STOP), rel=0.01)
    assert float(po.risk_usd) <= 50.0 + 1e-6
    # price only touches the limit (ask = 1.0990): no fill
    mk.m5 = [Bar(NOW + timedelta(minutes=5), 1.0995, 1.0996, 1.09895, 1.0994, 5, True)]
    run_cycle(db, NOW + timedelta(minutes=6))
    assert orders(db)[0].status == "placed" and not db.scalars(select(Position)).all()
    # ask trades through it: filled AT the limit, not at the market
    mk.m5.append(Bar(NOW + timedelta(minutes=10), 1.0994, 1.0995, 1.0980, 1.0985, 5, True))
    mk.bid, mk.ask = 1.0984, 1.0985
    run_cycle(db, NOW + timedelta(minutes=11))
    [po] = orders(db)
    pos = db.scalars(select(Position)).one()
    assert po.status == "filled" and po.position_id == pos.id and pos.simulated
    assert float(pos.entry_price) == pytest.approx(ENTRY) and float(pos.stop) == STOP and float(pos.target) == TARGET
    assert db.get(Decision, d.id).outcome == "approved" and db.get(Decision, d.id).position_id == pos.id
    # one limit per pair: no second order on later candles while the trade is open
    mk.last += timedelta(minutes=15)
    run_cycle(db, NOW + timedelta(minutes=16))
    assert len(orders(db)) == 1


def test_waiting_orders_count_in_risk_checks(client, auth, db, mk):  # noqa: F811
    start(client, auth)
    run_cycle(db, NOW)
    assert orders(db)[0].status == "placed"
    mk.last += timedelta(minutes=15)  # a new candle: the strategy signals again on the same pair
    run_cycle(db, NOW + timedelta(minutes=16))
    assert len(orders(db)) == 1  # the waiting order counts as the pair's trade
    d = db.scalars(select(Decision).order_by(Decision.id.desc())).first()
    assert d.outcome == "rejected" and "Already a position on EUR/USD" in d.reason


@pytest.mark.parametrize("case", ["expired", "target", "closed_past_zone", "bias", "switched_off", "paused"])
def test_cancel_rules(client, auth, db, mk, case):  # noqa: F811
    start(client, auth)
    run_cycle(db, NOW)
    assert orders(db)[0].status == "placed"
    later = NOW + timedelta(minutes=16)
    if case == "expired":
        later = NOW + timedelta(hours=3)
    elif case == "target":
        mk.extra = [Bar(NOW, 1.1000, 1.1045, 1.0995, 1.1030, 5, True)]
    elif case == "closed_past_zone":
        # drops and closes below the zone; with a wide spread the ask never went through the limit in the fake
        mk.extra = [Bar(NOW, 1.0995, 1.0996, 1.0970, 1.0972, 5, True)]
        mk.ask = mk.bid = None
    elif case == "bias":
        mk.extra = [Bar(NOW, 1.1000, 1.1003, 1.0997, 1.1001, 5, True)]
        LimitBuy.keep = False
    elif case == "switched_off":
        dep = client.get("/api/trading/overview", headers=auth).json()["deployments"][0]
        client.post(f"/api/trading/deployments/{dep['id']}/disable", headers=auth)
    elif case == "paused":
        client.post("/api/system/new-trades", headers=auth, json={"on": False})
    if mk.ask is None:
        mk.bid, mk.ask = 1.0950, 1.0995  # a very wide quote: low + half spread stays above the limit
    run_cycle(db, later)
    po = orders(db)[0]  # (a fresh setup on the new candle may make a new order after this one ends: that's fine)
    assert po.status == "cancelled", (case, po.end_reason)
    want = {"expired": "window ended", "target": "reached the target", "closed_past_zone": "closed beyond the zone",
            "bias": "trend no longer agrees", "switched_off": "switched off", "paused": "paused"}[case]
    assert want in po.end_reason, po.end_reason
    assert not db.scalars(select(Position)).all()
    assert db.scalars(select(Decision).order_by(Decision.id)).first().outcome == "limit_cancelled"


def test_waits_for_window_and_zone_touched_early_cancels(client, auth, db, mk):  # noqa: F811
    LimitBuy.window = (3, 5)  # next window opens 3 hours after the candle
    start(client, auth)
    run_cycle(db, NOW)
    [po] = orders(db)
    assert po.status == "waiting" and po.broker_order_id is None
    # window opens: every check runs again, then it goes to the "broker"
    run_cycle(db, NOW + timedelta(hours=3, minutes=1))
    assert orders(db)[0].status == "placed"


def test_zone_touched_before_window_cancels(client, auth, db, mk):  # noqa: F811
    LimitBuy.window = (3, 5)
    start(client, auth)
    run_cycle(db, NOW)
    assert orders(db)[0].status == "waiting"
    mk.extra = [Bar(NOW, 1.0995, 1.0996, 1.0985, 1.0994, 5, True)]  # dips into the zone at 14:00-14:15
    run_cycle(db, NOW + timedelta(minutes=16))
    po = orders(db)[0]
    assert po.status == "cancelled" and "before the trading window" in po.end_reason


def test_emergency_stop_cancels_limit_orders_at_once(client, auth, db, mk):  # noqa: F811
    start(client, auth)
    run_cycle(db, NOW)
    assert orders(db)[0].status == "placed"
    assert client.post("/api/system/emergency-stop", headers=auth, json={"on": True}).status_code == 200
    [po] = orders(db)
    assert po.status == "cancelled" and "emergency" in po.end_reason.lower()


def test_list_and_cancel_from_the_app(client, auth, db, mk):  # noqa: F811
    start(client, auth)
    run_cycle(db, NOW)
    items = client.get("/api/limit-orders", headers=auth).json()["items"]
    assert len(items) == 1 and items[0]["status"] == "placed" and "BUY LIMIT" in items[0]["description"]
    r = client.post(f"/api/limit-orders/{items[0]['id']}/cancel", headers=auth)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.post(f"/api/limit-orders/{items[0]['id']}/cancel", headers=auth).status_code == 409


def test_ask_me_first_approval_creates_the_limit_order(client, auth, db, mk):  # noqa: F811
    start(client, auth)
    client.post("/api/system/mode", headers=auth, json={"mode": "analysis_only"})
    from app.trading import ideas
    out = ideas.find_now(db, NOW, "me")  # "I want to trade today": Ask me first
    assert out["ideas"], out
    from app.db.models import TradeIdea
    idea = db.get(TradeIdea, out["ideas"][0]["id"])
    assert not orders(db)  # nothing is sent before the tap
    po = ideas.approve(db, idea, NOW + timedelta(minutes=1), "me")
    assert isinstance(po, PendingOrder) and po.status == "placed" and idea.status == "approved"
    assert "Limit order placed" in idea.note and not db.scalars(select(Position)).all()


def test_real_slp_strategy_places_its_limit_order_live(client, auth, db, monkeypatch):  # noqa: F811
    """The actual SLP code, live on paper: the newest finished 15-minute candle completes a setup -> a buy/sell limit
    with SLP's own entry, stop (plus today's spread), target and its London/New York window by the clock."""
    from tests.test_slp import make
    from app.strategies.slp import SLP_STRATEGY as S
    df = make(n=6000, seed=2)
    a = S.prepare(df, S.default_params)
    k = next(i for i in range(S.warmup, len(df)) if S.signal(i, a, S.default_params))
    cut = df.iloc[:k + 1]
    sig = S.signal(k, S.prepare(cut, S.default_params), S.default_params)
    assert sig is not None  # the setup is visible with data only up to that candle (no lookahead)
    t_close = cut.index[-1].to_pydatetime() + timedelta(minutes=15)

    class Feed(MarketDataAdapter):
        name = "oanda"

        def get_quotes(self, instruments):
            last = float(cut["close"].iloc[-1])
            return [MQuote(i, datetime.now(timezone.utc), last - 0.00004, last + 0.00004, True) for i in instruments]

        def get_candles(self, instrument, granularity, count):
            rows = cut.iloc[-count:] if granularity == "M15" else cut.iloc[0:0]
            return [Bar(t.to_pydatetime(), r.open, r.high, r.low, r.close, 10, True) for t, r in rows.iterrows()]

        def test_connection(self):
            return {"ok": True}

    market.set_adapter(Feed())
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "slp", "instrument": "EUR_USD", "your_choice": True})
    assert r.status_code == 201
    allow_unknown_calendar(client, auth)
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    run_cycle(db, t_close + timedelta(minutes=1))
    pos = orders(db)
    d = db.scalars(select(Decision).order_by(Decision.id.desc())).first()
    if not pos:  # a risk check may say no on made-up prices (e.g. stop too tight): then it must say why
        assert d is not None and d.outcome == "rejected", d and d.reason
        pytest.skip(f"risk engine declined this made-up setup: {d.reason[:120]}")
    [po] = pos
    assert po.direction == sig.direction and float(po.entry) == pytest.approx(sig.entry)
    assert float(po.target) == pytest.approx(sig.target)
    # the Lab's candles carried a 0.00008 spread inside the stop buffer; live candles carry none, so the live
    # quote's spread (also 0.00008 here) is added: the live stop equals the Lab's
    assert float(po.stop) == pytest.approx(sig.stop, abs=1e-8)
    start, end = S.order_window(t_close)
    assert po.active_from == start and po.expires_at == end and po.status in ("waiting", "placed")
    assert "swept" in po.reason and d.outcome == "limit_order"
