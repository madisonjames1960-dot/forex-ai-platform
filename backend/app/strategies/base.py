"""Strategy interface.

A strategy turns candles into arrays once (`prepare`) and then answers, at the close of bar i,
"is there a trade?" (`signal`). It may only read array values at index <= i. The same code is used
for backtests now and for paper/live trading later, so what was tested is what will run.
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.analysis.structure import find_swings


@dataclass(frozen=True)
class Signal:
    direction: int  # +1 buy, -1 sell
    stop: float
    target: float | None
    reason: str
    max_bars: int | None = None  # time exit
    # Limit order (SLP and other zone strategies). None = enter at the next candle's open, as before.
    entry: float | None = None          # limit price: fills only if price trades THROUGH it
    active_from: int | None = None      # first bar the order may fill (e.g. next session window)
    expires: int | None = None          # last bar it may fill; cancelled after
    invalid_close: float | None = None  # cancel if a candle closes beyond this (below for a buy, above for a sell)


@dataclass
class Strategy:
    key: str
    name: str
    version: str
    description: str
    default_params: dict
    grid: dict = field(default_factory=dict)  # small parameter grid for validation
    timeframe: str = "H1"
    warmup: int = 220

    def prepare(self, df: pd.DataFrame, p: dict) -> dict:
        raise NotImplementedError

    def signal(self, i: int, a: dict, p: dict) -> Signal | None:
        raise NotImplementedError

    def keep_pending(self, i: int, a: dict, p: dict, sig: Signal) -> bool:
        """Asked at the close of each bar while a limit order waits. False cancels it (e.g. bias changed)."""
        return True

    def param_sets(self) -> list[dict]:
        sets = [dict(self.default_params)]
        keys = list(self.grid)
        if not keys:
            return sets
        import itertools
        for combo in itertools.product(*[self.grid[k] for k in keys]):
            p = dict(self.default_params) | dict(zip(keys, combo))
            if p not in sets:
                sets.append(p)
        return sets

    def info(self) -> dict:
        return {"key": self.key, "name": self.name, "version": self.version, "description": self.description,
                "timeframe": self.timeframe, "default_params": self.default_params, "grid": self.grid}


def confirmed_swings(df: pd.DataFrame, width: int) -> dict:
    """Last and previous swing high/low as KNOWN at each bar.

    A swing at bar j is only confirmed at bar j+width (when the right-hand candles exist),
    so these arrays never contain information from the future.
    """
    n = len(df)
    sh1, sh2, sl1, sl2 = (np.full(n, np.nan) for _ in range(4))
    events = sorted(((s.index + width, s.kind, s.price) for s in find_swings(df, width, width)), key=lambda e: e[0])
    h = [np.nan, np.nan]
    lo = [np.nan, np.nan]
    k = 0
    for i in range(n):
        while k < len(events) and events[k][0] <= i:
            _, kind, price = events[k]
            if kind == "high":
                h = [price, h[0]]
            else:
                lo = [price, lo[0]]
            k += 1
        sh1[i], sh2[i], sl1[i], sl2[i] = h[0], h[1], lo[0], lo[1]
    return {"sh1": sh1, "sh2": sh2, "sl1": sl1, "sl2": sl2}


def ok(*vals) -> bool:
    return all(v is not None and np.isfinite(v) for v in vals)
