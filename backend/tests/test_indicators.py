"""Indicators are checked against small, separate, plain-loop reference implementations and hand-worked values."""
import math

import numpy as np
import pandas as pd
import pytest

from app.analysis.indicators import adx, atr, bollinger, ema, macd, rsi, sma
from app.analysis.structure import (break_of_structure, find_swings, nearest_levels, regime, sr_zones,
                                    structure_trend, volatility_state)


def frame(closes, spread=0.001):
    c = np.array(closes, dtype=float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread, "close": c},
                        index=pd.date_range("2026-01-01", periods=len(c), freq="h", tz="UTC"))


def random_walk(n=400, seed=1, drift=0.0):
    rng = np.random.default_rng(seed)
    return 1.1 + np.cumsum(rng.normal(drift, 0.001, n))


def test_sma_ema_hand_values():
    s = pd.Series([1, 2, 3, 4, 5, 6], dtype=float)
    assert sma(s, 3).tolist()[2:] == [2, 3, 4, 5]
    e = ema(s, 3)  # seed = mean(1,2,3)=2, k=0.5: 3, 4, 5
    assert math.isnan(e[1]) and e.tolist()[2:] == [2, 3, 4, 5]


def ref_rsi(closes, n=14):
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out = [100 - 100 / (1 + ag / al)]
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
        out.append(100 - 100 / (1 + ag / al))
    return out


def test_rsi_matches_reference_and_edges():
    c = random_walk(200)
    ours = rsi(pd.Series(c)).dropna().to_numpy()
    assert np.allclose(ours, ref_rsi(list(c)), atol=1e-9)
    assert rsi(pd.Series(np.arange(1, 40, dtype=float))).iloc[-1] == 100  # only gains
    assert rsi(pd.Series(np.full(40, 1.1))).iloc[-1] == 50  # flat


def test_atr_matches_reference():
    df = frame(random_walk(120))
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(df))]
    a = sum(tr[:14]) / 14
    ref = [a]
    for t in tr[14:]:
        a = (a * 13 + t) / 14
        ref.append(a)
    assert np.allclose(atr(df).dropna().to_numpy(), ref)


def test_macd_and_bollinger_shapes():
    c = pd.Series(random_walk(200))
    m = macd(c)
    assert m["macd"].first_valid_index() == 25 and m["signal"].first_valid_index() == 33
    assert np.allclose(m["hist"].dropna(), (m["macd"] - m["signal"]).dropna())
    b = bollinger(c)
    last = c.iloc[-20:]
    assert math.isclose(b["upper"].iloc[-1], last.mean() + 2 * last.std(ddof=0))


def test_adx_strong_in_trend_weak_in_noise():
    trend = frame(1.1 + np.arange(300) * 0.0008 + np.random.default_rng(2).normal(0, 0.0002, 300))
    noise = frame(1.1 + np.random.default_rng(3).normal(0, 0.0008, 300))
    assert adx(trend)["adx"].iloc[-1] > 40
    assert adx(noise)["adx"].iloc[-1] < 25
    assert regime(trend)["regime"] == "trending" and regime(trend)["direction"] == "up"


def zigzag(points, steps=6):
    out = []
    for a, b in zip(points, points[1:]):
        out.extend(np.linspace(a, b, steps, endpoint=False))
    out.append(points[-1])
    return out


def test_swings_structure_and_bos():
    up = frame(zigzag([1.10, 1.12, 1.11, 1.13, 1.12, 1.14, 1.13, 1.135]))
    sw = find_swings(up, 2, 2)
    st = structure_trend(sw)
    assert st["trend"] == "up" and st["highs"] == "HH" and st["lows"] == "HL"
    down = frame(zigzag([1.14, 1.12, 1.13, 1.11, 1.12, 1.10, 1.11, 1.095]))
    assert structure_trend(find_swings(down, 2, 2))["trend"] == "down"
    breakout = frame(zigzag([1.10, 1.12, 1.11, 1.125]) + [1.13])
    assert break_of_structure(breakout, find_swings(breakout, 2, 2)) == "bullish"


def test_no_lookahead_in_swings():
    df = frame(zigzag([1.10, 1.12, 1.11, 1.13]))
    full = {(s.index, s.kind) for s in find_swings(df, 3, 3)}
    for cut in range(10, len(df)):
        partial = {(s.index, s.kind) for s in find_swings(df.iloc[:cut], 3, 3)}
        assert partial <= full  # a swing seen earlier never disappears later


def test_zones_and_nearest_levels():
    df = frame(zigzag([1.10, 1.12, 1.10, 1.12, 1.10, 1.11]))
    zones = sr_zones(find_swings(df, 2, 2), atr_value=0.004)
    top = max(zones, key=lambda z: z["mid"])
    assert top["touches"] >= 2 and abs(top["mid"] - 1.121) < 0.003
    lv = nearest_levels(zones, 1.11)
    assert lv["resistance"]["low"] > 1.11 and lv["support"]["high"] < 1.11


def test_volatility_state():
    a = pd.Series(np.r_[np.full(99, 0.001), 0.003])
    assert volatility_state(a)["state"] == "high"
    assert volatility_state(pd.Series(np.r_[np.full(99, 0.003), 0.001]))["state"] == "low"
    assert volatility_state(pd.Series([0.001] * 5))["state"] == "unknown"


@pytest.mark.parametrize("n", [5, 20])
def test_indicators_nan_when_too_short(n):
    df = frame(random_walk(n))
    assert atr(df, 30).isna().all() and rsi(df["close"], 30).isna().all()
