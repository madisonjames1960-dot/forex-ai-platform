"""Technical indicators on a candle DataFrame (columns: open, high, low, close; index = time).

Wilder-smoothed indicators (RSI, ATR, ADX) are seeded with a simple average of the first n values,
matching the classic definitions. Values before enough history exists are NaN, never guessed.
"""
import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    """EMA seeded with the SMA of the first n values."""
    vals = s.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    if len(vals) >= n:
        k = 2 / (n + 1)
        prev = vals[:n].mean()
        out[n - 1] = prev
        for i in range(n, len(vals)):
            prev = vals[i] * k + prev * (1 - k)
            out[i] = prev
    return pd.Series(out, index=s.index)


def _wilder(values: np.ndarray, n: int, start: int) -> np.ndarray:
    """Wilder smoothing. `start` = first index with a valid input value."""
    out = np.full(len(values), np.nan)
    if len(values) - start < n:
        return out
    prev = values[start:start + n].mean()
    out[start + n - 1] = prev
    for i in range(start + n, len(values)):
        prev = (prev * (n - 1) + values[i]) / n
        out[i] = prev
    return out


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    diff = close.diff().to_numpy()
    gain = np.where(diff > 0, diff, 0.0)
    loss = np.where(diff < 0, -diff, 0.0)
    ag, al = _wilder(gain, n, 1), _wilder(loss, n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = ag / al
        r = 100 - 100 / (1 + rs)
    r = np.where((al == 0) & (ag > 0), 100.0, r)
    r = np.where((al == 0) & (ag == 0), 50.0, r)
    r[np.isnan(ag)] = np.nan
    return pd.Series(r, index=close.index)


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return pd.Series(_wilder(true_range(df).to_numpy(), n, 1), index=df.index)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    valid = line.dropna()
    sig = pd.Series(np.nan, index=close.index)
    sig.loc[valid.index] = ema(valid, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    return pd.DataFrame({"mid": mid, "upper": upper, "lower": lower, "width": (upper - lower) / mid})


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff().to_numpy()
    down = (-df["low"].diff()).to_numpy()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = true_range(df).to_numpy()
    tr_s, p_s, m_s = _wilder(tr, n, 1), _wilder(plus_dm, n, 1), _wilder(minus_dm, n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * p_s / tr_s
        mdi = 100 * m_s / tr_s
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where(np.isfinite(dx), dx, np.nan)
    first = n  # first valid dx index
    adx_v = _wilder(np.nan_to_num(dx, nan=0.0), n, first) if len(df) > 2 * n else np.full(len(df), np.nan)
    return pd.DataFrame({"adx": adx_v, "plus_di": pdi, "minus_di": mdi}, index=df.index)


def bars_to_frame(bars: list[dict]) -> pd.DataFrame:
    """Candles from the API/service (dicts with time in unix seconds) -> DataFrame."""
    df = pd.DataFrame(bars)
    if df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "complete"])
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    return df.set_index("time")[["open", "high", "low", "close", "volume", "complete"]].astype(
        {"open": float, "high": float, "low": float, "close": float})
