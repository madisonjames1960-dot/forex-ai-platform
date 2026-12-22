"""SLP strategy (owner's rulebook) and limit orders in the backtest engine."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from app.backtest.engine import AccountSettings, Costs, run
from app.strategies.base import Signal, Strategy
from app.strategies.slp import NY, SLP_STRATEGY as S

P = S.default_params


@pytest.fixture
def db():
    from app.db.session import get_db
    gen = get_db()
    s = next(gen)
    yield s
    s.close()


def make(n=23000, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-06 00:00", periods=n * 2, freq="15min", tz="UTC")
    idx = idx[idx.weekday < 5][:n]
    drift = np.repeat(rng.normal(0, 0.00012, n // 400 + 1), 400)[:n]
    close = 1.10 + np.cumsum(drift + rng.standard_t(4, n) * 0.0006)
    open_ = np.r_[close[0], close[:-1]]
    wig = np.abs(rng.normal(0, 0.0005, (2, n)))
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + wig[0],
                         "low": np.minimum(open_, close) - wig[1], "close": close, "volume": 100,
                         "spread": 0.00008}, index=idx)


@pytest.fixture(scope="module")
def data():
    out = []
    for seed in (1, 2, 3):
        df = make(seed=seed)
        a = S.prepare(df, P)
        out.append((df, a, [(i, S.signal(i, a, P)) for i in range(S.warmup, len(df)) if S.signal(i, a, P)]))
    return out


def test_every_setup_follows_the_rulebook(data):
    total = buys = 0
    for df, a, sigs in data:
        ny = df.index.tz_convert(NY)
        for i, s in sigs:
            total += 1
            d = s.direction
            buys += d == 1
            side = a["buy"] if d == 1 else a["sell"]
            risk = (s.entry - s.stop) * d
            assert risk > 0 and (s.target - s.entry) * d >= P["rr"] * risk - 1e-9  # target at least 2R away
            assert (s.invalid_close - s.stop) * d > 0 and (s.entry - s.invalid_close) * d >= 0  # zone is between
            assert side["bias"][i] == 1  # 4-hour bias agrees
            assert not (ny[i].weekday() == 4 and ny[i].hour >= 12)  # no new orders Friday afternoon
            assert s.active_from > i and s.expires >= s.active_from
            for j in (s.active_from, s.expires):  # the order can only fill in London or New York open (NY time)
                if j < len(df):
                    assert ny[j].hour in (2, 3, 4, 7, 8, 9), ny[j]
            assert "swept" in s.reason and ("buy limit" if d == 1 else "sell limit") in s.reason
    assert total >= 20 and 0 < buys < total  # both sides are found


def test_no_peeking_at_future_prices(data):
    """The setup found at a candle must be the same when the data stops at that candle (no lookahead)."""
    df, a, sigs = data[0]
    rng = np.random.default_rng(7)
    checks = [i for i, _ in sigs[:6]] + list(rng.integers(S.warmup + 100, len(df) - 1, 4))
    for k in checks:
        cut = df.iloc[:k + 1]
        b = S.prepare(cut, P)
        full, part = S.signal(k, a, P), S.signal(k, b, P)
        assert (full is None) == (part is None), k
        if full:
            for f in ("direction", "entry", "stop", "target", "invalid_close", "reason"):
                assert getattr(full, f) == pytest.approx(getattr(part, f)) if isinstance(getattr(full, f), float) \
                    else getattr(full, f) == getattr(part, f), (k, f)


def test_unfinished_4_hour_candle_is_not_used():
    df = make(n=3000)
    # cut in the middle of a 4-hour block: the newest (unfinished) 4-hour candle must not count yet
    from app.strategies.slp import _h4
    ny = df.index.tz_convert(NY)
    for k in range(2000, 2016):
        h4, done, ends = _h4(df.iloc[:k], ny[:k])
        last = ny[k - 1]
        finished = (last.hour + 7) % 24 % 4 == 3 and last.minute == 45
        assert (len(ends) and ends[-1] == k - 1) == finished


def test_slp_backtest_runs_and_uses_limit_orders(data):
    df, a, sigs = data[2]
    res = run(df, a, S, P, "EUR_USD", Costs(), AccountSettings(), 0, len(df))
    assert res.trades, "some limit orders should fill"
    for t in res.trades:
        assert "limit" in t.reason
        assert pd.Timestamp(t.entry_time).tz_convert(NY).hour in (2, 3, 4, 7, 8, 9)  # filled inside a window
    assert res.skipped >= 0


# ---- the engine's limit-order rules, on hand-made candles ----

class OneLimit(Strategy):
    def __init__(self, sig_at, sig, keep=True):
        super().__init__("t", "t", "1", "", {}, warmup=1)
        self.sig_at, self.sig, self.keep = sig_at, sig, keep

    def prepare(self, df, p):
        return {}

    def signal(self, i, a, p):
        return self.sig if i == self.sig_at else None

    def keep_pending(self, i, a, p, sig):
        return self.keep


def bars(rows):
    idx = pd.date_range("2025-03-03 07:00", periods=len(rows), freq="15min", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx).assign(volume=1, spread=1e-9)  # ~no spread


BUY = Signal(1, 1.0950, 1.1100, "buy limit test", entry=1.1000, active_from=2, expires=6, invalid_close=1.0980)
FLAT = (1.1020, 1.1030, 1.1010, 1.1020)


def go(rows, sig=BUY, keep=True):
    return run(bars(rows), {}, OneLimit(1, sig, keep), {}, "EUR_USD", Costs(slippage_pips=0), AccountSettings(), 0, len(rows))


def test_limit_fills_only_when_price_trades_through():
    r = go([FLAT, FLAT, (1.1020, 1.1025, 1.1000, 1.1010), FLAT, FLAT, FLAT, FLAT, FLAT])  # touches 1.1000, no more
    assert r.trades == []
    r = go([FLAT, FLAT, (1.1020, 1.1025, 1.0999, 1.1010), (1.1010, 1.1101, 1.1005, 1.1090), FLAT])
    assert len(r.trades) == 1 and r.trades[0].entry == pytest.approx(1.1000) and r.trades[0].exit_reason == "target"


def test_fill_candle_counts_only_the_stop():
    # fills and reaches the target in the same candle: the target is NOT counted on the fill candle
    r = go([FLAT, FLAT, (1.1020, 1.1105, 1.0995, 1.1010), FLAT, FLAT, FLAT, FLAT, FLAT, FLAT])
    assert len(r.trades) == 1 and r.trades[0].exit_reason == "end of data"
    # fills and hits the stop in the same candle: counted as a loss
    r = go([FLAT, FLAT, (1.1020, 1.1025, 1.0940, 1.0960), FLAT])
    assert r.trades[0].exit_reason == "stop" and r.trades[0].r < 0


def test_limit_cancel_rules():
    touch_early = (1.1020, 1.1025, 1.0990, 1.1010)
    # touched before its window opens -> the zone is used up, cancelled
    r = go([FLAT, FLAT, touch_early, touch_early, FLAT], sig=replace(BUY, active_from=3))
    assert r.trades == [] and r.skipped == 1
    # target reached before filling -> cancelled
    r = go([FLAT, FLAT, (1.1020, 1.1110, 1.1015, 1.1050), (1.1050, 1.1055, 1.0990, 1.1000), FLAT])
    assert r.trades == []
    # a close below the zone -> cancelled (even though price is back later)
    r = go([FLAT, FLAT, (1.1020, 1.1025, 1.1002, 1.0975), (1.0990, 1.1000, 1.0985, 1.0995), FLAT, FLAT])
    assert r.trades == []
    # window over -> cancelled
    r = go([FLAT] * 7 + [(1.1020, 1.1025, 1.0990, 1.1010), FLAT])
    assert r.trades == []
    # the strategy says the setup is gone (4-hour bias changed) -> cancelled
    r = go([FLAT, FLAT, FLAT, (1.1020, 1.1025, 1.0990, 1.1010), FLAT], keep=False)
    assert r.trades == []


def test_market_signals_still_work_the_old_way():
    sig = replace(BUY, entry=None, active_from=None, expires=None, invalid_close=None)
    r = go([FLAT, FLAT, (1.1020, 1.1101, 1.1015, 1.1090), FLAT], sig=sig)
    assert len(r.trades) == 1 and r.trades[0].entry == pytest.approx(1.1020)  # next candle's open


def test_slp_is_in_the_lab_and_can_be_switched_on(client, auth):
    r = client.get("/api/lab/strategies", headers=auth).json()["strategies"]
    slp = [s for s in r if s["key"] == "slp"][0]
    assert slp["timeframe"] == "M15"
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "slp", "instrument": "EUR_USD"})
    assert r.status_code == 409 and "by your choice" in r.json()["detail"]  # not Lab-passed: only by choice
    r = client.post("/api/trading/deployments", headers=auth, json={"strategy": "slp", "instrument": "EUR_USD", "your_choice": True})
    assert r.status_code == 201
    assert client.post("/api/lab/data/sync", headers=auth,
                       json={"instruments": ["EUR_USD"], "timeframe": "M15", "years": 5}).status_code == 422


def test_lab_tests_slp_on_15_minute_candles(client, auth, db):
    """A Lab job with SLP loads 15-minute candles (not 1-hour) and records the run as M15."""
    from app.db.models import BacktestRun
    from app.jobs import worker
    from app.lab import jobs as _h  # noqa: F401  (registers the job handlers)
    from app.market_data.base import Bar
    from app.market_data import service as market
    df = make(n=9000, seed=3)
    end = pd.Timestamp.now(tz="UTC").floor("15min") - pd.Timedelta(minutes=15)
    df.index = df.index + (end - df.index[-1])  # make it recent so a 1-year test includes it
    market.store_bars(db, "EUR_USD", "M15", [Bar(t.to_pydatetime(), r.open, r.high, r.low, r.close, 100, True, 0.00008)
                                             for t, r in df.iterrows()], "test")
    db.commit()
    job = client.post("/api/lab/backtests", headers=auth,
                      json={"strategies": ["slp", "trend_following"], "instruments": ["EUR_USD"], "years": 1}).json()
    worker.run_once()
    res = client.get(f"/api/lab/jobs/{job['id']}", headers=auth).json()
    assert res["status"] == "done", res["error"]
    assert [r["strategy"] for r in res["result"]["runs"]] == ["slp"]  # trend following has no 1-hour data here
    assert "only 0 1-hour candles" in res["result"]["notes"][0]
    run = db.get(BacktestRun, res["result"]["runs"][0]["run_id"])
    assert run.timeframe == "M15"
