"""Rule recipes (methods copied from a video): checking, wording, no look-ahead, and backtests."""
import numpy as np
import pytest
from pydantic import ValidationError

from app.analysis.indicators import ema
from app.backtest.engine import run
from app.strategies.rules import Recipe, RuleStrategy
from tests.test_backtest import market

EMA_CROSS = {
    "long": [{"left": {"ind": "ema", "period": 9}, "op": "crosses_above", "right": {"ind": "ema", "period": 21}},
             {"left": {"ind": "rsi"}, "op": ">", "right": {"value": 50}}],
    "short": [{"left": {"ind": "ema", "period": 9}, "op": "crosses_below", "right": {"ind": "ema", "period": 21}}],
    "stop": {"kind": "atr", "mult": 1.5},
    "target": {"rr": 2},
    "max_bars": 48,
    "sessions": ["london", "new_york", "london"],
}


def strat(recipe=EMA_CROSS):
    return RuleStrategy("custom_1", "EMA cross", "c1", "test", Recipe.model_validate(recipe))


def test_recipe_wording_and_defaults():
    r = Recipe.model_validate(EMA_CROSS)
    assert r.sessions == ["london", "new_york"]
    assert r.long[1].left.period == 14  # RSI default
    t = r.plain()
    assert t["buy"] == ["9 EMA crosses above 21 EMA", "RSI(14) is above 50"]
    assert t["sell"] == ["9 EMA crosses below 21 EMA"]
    assert t["stop"] == "1.5 x ATR(14) from the entry"
    assert t["exit"] == "take profit at 2 times the risk; close after 48 candles if still open"
    assert t["sessions"] == ["London", "New York"]


@pytest.mark.parametrize("bad", [
    {**EMA_CROSS, "long": [], "short": []},                                   # no rules
    {**EMA_CROSS, "target": {"kind": "none"}},                                # no take-profit
    {**EMA_CROSS, "stop": {"kind": "atr"}},                                   # stop without size
    {**EMA_CROSS, "long": [{"left": {"value": 1}, "op": ">", "right": {"value": 2}}]},
    {**EMA_CROSS, "long": [{"left": {"ind": "vwap"}, "op": ">", "right": {"value": 2}}]},  # unknown tool
    {**EMA_CROSS, "long": [{"left": {"ind": "close", "shift": -1}, "op": ">", "right": {"value": 1}}]},  # future
])
def test_bad_recipes_are_refused(bad):
    with pytest.raises(ValidationError):
        Recipe.model_validate(bad)


def test_matches_a_hand_written_ema_cross():
    df = market(1500)
    s = strat({**EMA_CROSS, "long": EMA_CROSS["long"][:1], "sessions": []})
    p = s.default_params
    a = s.prepare(df, p)
    f, sl = ema(df["close"], 9).to_numpy(), ema(df["close"], 21).to_numpy()
    for i in range(s.warmup, len(df)):
        sig = s.signal(i, a, p)
        up = f[i - 1] <= sl[i - 1] and f[i] > sl[i]
        down = f[i - 1] >= sl[i - 1] and f[i] < sl[i]
        assert (sig is not None) == (up or down)
        if sig:
            assert sig.direction == (1 if up else -1)
            risk = (df["close"].iloc[i] - sig.stop) * sig.direction
            assert risk == pytest.approx(1.5 * a["atr"][i])
            assert (sig.target - df["close"].iloc[i]) * sig.direction == pytest.approx(2 * risk)
            assert sig.max_bars == 48


SWING = {
    "long": [{"left": {"ind": "close"}, "op": ">", "right": {"ind": "highest_high", "period": 20}},
             {"left": {"ind": "adx"}, "op": ">", "right": {"value": 20}},
             {"left": {"ind": "macd_hist"}, "op": ">", "right": {"ind": "macd_hist", "shift": 1}}],
    "short": [{"left": {"ind": "close"}, "op": "<", "right": {"ind": "bb_lower"}},
              {"left": {"ind": "close"}, "op": "<", "right": {"ind": "swing_low"}}],
    "stop": {"kind": "swing", "width": 3},
    "target": {"rr": 1.5},
}


@pytest.mark.parametrize("recipe", [EMA_CROSS, SWING])
def test_rules_have_no_lookahead(recipe):
    s = strat(recipe)
    df = market(1200)
    p = s.default_params
    full = s.prepare(df, p)
    for cut in (700, 950):
        part = s.prepare(df.iloc[:cut], p)
        for i in range(s.warmup, cut):
            a, b = s.signal(i, full, p), s.signal(i, part, p)
            assert a == b


@pytest.mark.parametrize("recipe", [EMA_CROSS, SWING])
def test_recipes_backtest_with_every_grid_setting(recipe):
    s = strat(recipe)
    df = market(3000)
    sets = s.param_sets()
    assert len(sets) == 9
    for p in sets:
        res = run(df, s.prepare(df, p), s, p, "EUR_USD")
        assert all(np.isfinite(t.pnl_usd) for t in res.trades)
    assert len(run(df, s.prepare(df, s.default_params), s, s.default_params, "EUR_USD").trades) > 5


def test_pips_stop_uses_jpy_pip_size():
    df = market(800)
    df[["open", "high", "low", "close"]] *= 100  # a JPY-like price
    s = strat({**EMA_CROSS, "stop": {"kind": "pips", "pips": 20}, "sessions": []})
    a = s.prepare(df, s.default_params)
    sigs = [(i, s.signal(i, a, s.default_params)) for i in range(s.warmup, len(df))]
    i, sig = next((i, x) for i, x in sigs if x)
    assert abs(df["close"].iloc[i] - sig.stop) == pytest.approx(0.20)
