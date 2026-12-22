"""Each strategy's conditions (what is met / still pending) must agree exactly with its real trade rule,
and must never use prices from after the candle being explained."""
import numpy as np
import pandas as pd
import pytest

from app.strategies.library import STRATEGIES


def make(n, freq, seed, base=1.10, vol=0.0012):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-06 00:00", periods=n * 2, freq=freq, tz="UTC")
    idx = idx[idx.weekday < 5][:n]
    drift = np.repeat(rng.normal(0, vol / 5, n // 150 + 1), 150)[:n]  # trending and ranging spells
    close = base + np.cumsum(drift + rng.standard_t(4, n) * vol / 2)
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, vol / 6, n)
    wig = np.abs(rng.normal(0, vol / 2, (2, n)))
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + wig[0],
                         "low": np.minimum(open_, close) - wig[1], "close": close, "volume": 100}, index=idx)


H1 = [k for k, s in STRATEGIES.items() if s.timeframe == "H1"]


def check_agreement(strat, df, p, start):
    a = strat.prepare(df, p)
    fired = 0
    for i in range(start, len(df)):
        sig = strat.signal(i, a, p)
        sides = strat.conditions(i, a, p)
        if sides is None:
            assert sig is None, f"{strat.key} bar {i}: a trade with no explanation"
            continue
        full = [k for k in ("buy", "sell") if sides[k] and all(c.met for c in sides[k])]
        if sig is None:
            assert not full, f"{strat.key} bar {i}: all {full} conditions met but no trade"
        else:
            fired += 1
            want = "buy" if sig.direction == 1 else "sell"
            assert full == [want], f"{strat.key} bar {i}: trade {want} but full sides {full}"
            res = strat.assess(i, a, p)
            assert res["ready"] and res["direction"] == want and res["score"] == 100
    return fired


@pytest.mark.parametrize("key", H1)
def test_conditions_agree_with_the_trade_rule(key):
    s = STRATEGIES[key]
    fired = 0
    for seed in (1, 2, 3):
        fired += check_agreement(s, make(4000, "1h", seed), s.default_params, 30)
    assert fired > 0, f"{key}: no trades in the test data, so the check proved nothing"


def test_slp_conditions_agree_with_the_trade_rule():
    s = STRATEGIES["slp"]
    fired = 0
    for seed in (1, 2):
        df = make(9000, "15min", seed, vol=0.0006)
        fired += check_agreement(s, df, s.default_params, s.warmup)
    assert fired > 0


@pytest.mark.parametrize("key", H1 + ["slp"])
def test_conditions_never_use_later_prices(key):
    s = STRATEGIES[key]
    n, freq = (9000, "15min") if key == "slp" else (1500, "1h")
    df = make(n, freq, 7)
    a = s.prepare(df, s.default_params)
    for i in range(len(df) - 400, len(df), 37):
        cut = s.prepare(df.iloc[: i + 1], s.default_params)
        assert s.assess(i, a, s.default_params) == s.assess(i, cut, s.default_params), f"{key} bar {i}"


def test_assess_explains_a_developing_setup_in_words():
    s = STRATEGIES["trend_following"]
    df = make(1500, "1h", 4)
    a = s.prepare(df, s.default_params)
    seen = [s.assess(i, a, s.default_params) for i in range(300, len(df))]
    developing = [r for r in seen if not r["ready"] and 0 < r["met"] < r["total"]]
    assert developing
    r = developing[0]
    assert "Waiting for:" in r["summary"] and r["waiting"] and r["invalidation"]
    assert 0 < r["score"] < 100 and r["score"] == round(100 * r["met"] / r["total"])


def test_custom_method_conditions_agree_with_its_rules():
    from tests.test_rules import EMA_CROSS
    from app.strategies.rules import Recipe, RuleStrategy
    s = RuleStrategy("custom_1", "EMA cross", "c1", "test", Recipe.model_validate(EMA_CROSS))
    fired = sum(check_agreement(s, make(3000, "1h", seed), s.default_params, 30) for seed in (1, 2))
    assert fired > 0
