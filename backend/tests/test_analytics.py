"""Phase E: analytics never mix backtest, paper, demo, real money and signals; the account banner; and the user's own
switch for real money before an edge is proven."""
from datetime import timedelta

from sqlalchemy import select

from app.core.tenant import as_user
from app.db.models import Decision, Position, SystemState
from app.db.session import get_db
from app.trading import analytics as an
from app.trading import plan
from app.trading.cycle import run_cycle
from tests import conftest
from tests.test_brokers import ANN_ACCOUNT, ANN_TOKEN, PW, connect, oanda_accounts, user  # noqa: F401
from tests.test_live import LIVE_ACCOUNT, _live_account, live_switch, starter_limits  # noqa: F401
from tests.test_plan import THIN
from tests.test_trading import NOW, allow_unknown_calendar, db, fake, promising_run  # noqa: F401
from tests.conftest import automatic


def _closed(db, broker, r, pnl, days_ago=1, strategy="always", inst="EUR_USD", n=[0]):
    n[0] += 1
    t = NOW - timedelta(days=days_ago)
    p = Position(client_order_id=f"t-{broker}-{n[0]}", simulated=not broker.endswith(("_live", "_practice")), broker=broker,
                 strategy=strategy, version="1.0", instrument=inst, direction=1, units=1000, entry_price=1.1, stop=1.099,
                 target=1.102, risk_usd=10, entry_spread=0.0001, reason="test", status="closed", opened_at=t - timedelta(hours=3),
                 checked_until=t, closed_at=t, exit_price=1.101, exit_reason="target" if r > 0 else "stop", pnl_usd=pnl, r=r,
                 mfe_pips=5, mae_pips=2, cost_usd=0.5, memory={"slippage_pips": 0.4})
    db.add(p)
    db.commit()
    return p


def test_source_of():
    assert [an.source_of(b) for b in ("paper", None, "signals", "oanda_practice", "metaapi_live", "capital_practice")] == \
        ["paper", "paper", "signals", "demo", "real", "demo"]


def test_results_are_kept_apart(client, auth, db, fake):
    for r, pnl in ((2, 20), (-1, -10), (2, 20)):
        _closed(db, "paper", r, pnl)
    _closed(db, "oanda_practice", -1, -10, days_ago=40)
    _closed(db, "oanda_live", 1.5, 15)
    _closed(db, "signals", 2, 20)
    promising_run(db, summary=THIN)
    a = client.get("/api/trading/analytics", headers=auth).json()
    assert a["source"] == "paper" and a["current_source"] == "paper" and a["metrics"]["trades"] == 3  # paper only
    assert {t["key"]: t["trades"] for t in a["sources"]} == {"backtest": 31, "paper": 3, "demo": 1, "real": 1, "signals": 1}
    assert a["by_pair"]["EUR/USD"]["trades"] == 3 and a["by_timeframe"] == {"H1": a["by_pair"]["EUR/USD"]}
    assert a["by_week"] and a["by_month"] and a["best"][0]["r"] == 2 and a["worst"][0]["r"] == -1
    assert a["metrics"]["avg_entry_slippage_pips"] == 0.4 and "Paper" in a["label"]
    real = client.get("/api/trading/analytics?source=real", headers=auth).json()
    assert real["metrics"]["trades"] == 1 and real["metrics"]["net_usd"] == 15 and "Real money" in real["label"]
    demo = client.get("/api/trading/analytics?source=demo", headers=auth).json()
    assert demo["metrics"]["trades"] == 1 and demo["metrics"]["net_usd"] == -10
    bt = client.get("/api/trading/analytics?source=backtest", headers=auth).json()
    assert bt["backtest"][0]["trades"] == 31 and bt["backtest"][0]["expectancy_r"] == 0.12 and "never saw" in bt["label"]
    row = next(x for x in a["compare"] if x["pair"] == "EUR/USD")
    assert row["backtest"]["trades"] == 31 and row["paper"]["trades"] == 3 and row["real"]["trades"] == 1
    assert row["health"] == "too_early"  # fewer than 10 practice trades: too early to judge
    assert client.get("/api/trading/analytics?source=nope", headers=auth).status_code == 422


def test_compare_health():
    class R:  # a Lab run stand-in
        verdict, summary = "promising", {"out_of_sample": {"trades": 80, "expectancy_r": 0.3, "win_rate": 50}}

    class P:
        def __init__(self, r):
            self.strategy, self.instrument, self.broker, self.r, self.pnl_usd = "s", "EUR_USD", "paper", r, r * 10
    good = an.compare([P(0.4)] * 12, {("s", "EUR_USD"): R()}, {})[0]
    weak = an.compare([P(0.05)] * 12, {("s", "EUR_USD"): R()}, {})[0]
    bad = an.compare([P(-0.2)] * 12, {("s", "EUR_USD"): R()}, {})[0]
    assert (good["health"], weak["health"], bad["health"]) == ("as_tested", "weaker", "losing")


def test_status_banner(client, auth):
    b = client.get("/api/system/status", headers=auth).json()["account"]
    assert b["source"] == "analysis" and "no trades" in b["text"] and b["real"] is False
    client.post("/api/system/mode", headers=auth, json={"mode": "paper"})
    automatic(client, auth)  # the owner's own switch: trades go out without a tap
    b = client.get("/api/system/status", headers=auth).json()["account"]
    assert b["source"] == "paper" and "pretend money" in b["text"]


def test_real_before_proof_switch_needs_password_and_phrase(client, auth):
    r = client.post("/api/system/real-unproven", headers=auth, json={"on": True, "password": "wrong", "confirm_text": "my risk"})
    assert r.status_code == 403
    assert client.post("/api/system/real-unproven", headers=auth, json={"on": True, "password": "x", "confirm_text": "ok"}).status_code == 422
    assert client.get("/api/system/status", headers=auth).json()["real_unproven"] is False


def test_real_money_before_proof_is_your_choice(client, auth, fake, oanda_accounts, live_switch, monkeypatch):  # noqa: F811
    conftest.TEST_USER["id"] = None
    live_switch(True)
    _live_account(oanda_accounts, monkeypatch)
    ann = user(client, "ann@example.com", "Ann")
    me = client.get("/api/auth/me", headers=ann).json()["id"]
    live = connect(client, ann, LIVE_ACCOUNT, ANN_TOKEN, "live").json()["id"]
    assert client.post("/api/system/live-unlock", headers=ann, json={"password": PW, "confirm_text": "real money"}).status_code == 200
    starter_limits(client, ann)
    assert client.post("/api/system/broker", headers=ann, json={"broker": "oanda_live", "account": live}).status_code == 200
    s = next(get_db())
    with as_user(s, me):
        promising_run(s, summary=THIN)
    s.close()
    assert client.post("/api/trading/deployments", headers=ann, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
    allow_unknown_calendar(client, ann)
    client.post("/api/system/mode", headers=ann, json={"mode": "paper"})
    automatic(client, ann)  # the owner's own switch: trades go out without a tap
    client.post("/api/system/new-trades", headers=ann, json={"on": True})
    import app.trading.state as st_mod
    monkeypatch.setattr(st_mod, "demo_record", lambda *a, **k: (True, "Demo record: 25 trades, +0.30R per trade."))
    r = client.post("/api/system/real-unproven", headers=ann, json={"on": True, "password": PW, "confirm_text": "my risk"})
    assert r.status_code == 200 and client.get("/api/system/status", headers=ann).json()["real_unproven"] is True
    banner = client.get("/api/system/status", headers=ann).json()["account"]
    assert banner["real"] is True and banner["text"].startswith("REAL MONEY") and "···" in banner["text"]
    s = next(get_db())
    with as_user(s, me):
        run_cycle(s, NOW)
        d = s.scalars(select(Decision).order_by(Decision.id.desc())).first()
        assert d.outcome == "approved" and d.proposal["plan"]["verdict"] == plan.OWNER_CHOICE
        assert "your choice" in d.proposal["plan"]["verdict_reason"]
    s.close()
    assert len(oanda_accounts["ann"].open()) == 1
    # Locking real money ends the choice too
    assert client.post("/api/system/live-lock", headers=ann).status_code == 200
    s = next(get_db())
    with as_user(s, me):
        assert s.scalars(select(SystemState)).first().real_unproven_at is None
    s.close()


def test_choice_never_covers_a_plan_without_unseen_results():
    p = plan.build(instrument="EUR_USD", direction=1, entry=1.1, stop=1.098, target=1.104, units=1000, risk_usd=2,
                   strategy="x", tested=None, real_money=True)
    assert plan.owner_choice(p)["verdict"] == "NO TRADE" and plan.blocks_real_money(p)
