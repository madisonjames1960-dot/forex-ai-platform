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


@dataclass(frozen=True)
class Cond:
    """One entry rule of a strategy, checked at the close of a bar. Used to explain what is met and what is
    still pending. A strategy's signal fires exactly when every condition of one side is met (tested)."""
    name: str
    met: bool
    detail: str = ""


def _f(x, nd=5) -> str:
    return "n/a" if x is None or not np.isfinite(x) else f"{x:.{nd}g}"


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

    def conditions(self, i: int, a: dict, p: dict) -> dict | None:
        """{"buy": [Cond...], "sell": [Cond...]} at bar i, from the same arrays as signal(). None = not explained."""
        return None

    def invalidation(self, side: int, i: int, a: dict, p: dict) -> str:
        """In words: what would make the developing idea wrong."""
        return ""

    def assess(self, i: int, a: dict, p: dict) -> dict:
        """Where this strategy stands at bar i: the side closest to a trade, each condition met or pending, and a
        plain summary. score = share of that side's conditions met (0-100). It is NOT a chance of winning."""
        sig = self.signal(i, a, p)
        sides = self.conditions(i, a, p)
        if not sides:
            return {"direction": None if sig is None else ("buy" if sig.direction == 1 else "sell"),
                    "ready": sig is not None, "met": int(sig is not None), "total": 1, "score": 100 if sig else 0,
                    "conditions": [], "waiting": [], "summary": sig.reason if sig else "No setup.", "invalidation": ""}
        if sig is not None:
            side = "buy" if sig.direction == 1 else "sell"
        else:
            nb, ns = (sum(c.met for c in sides[k]) for k in ("buy", "sell"))
            # the side with more rules met; on a tie, the side whose first rule (usually the trend) holds
            side = "buy" if nb > ns or (nb == ns and not (sides["sell"] and sides["sell"][0].met)) else "sell"
        conds = sides[side]
        met = [c for c in conds if c.met]
        waiting = [c for c in conds if not c.met]
        total = max(len(conds), 1)
        if sig is not None:
            summary = f"Setup ready ({side}): {sig.reason}."
        elif not met:
            summary = "No setup forming: none of its entry conditions are met."
        else:
            summary = (f"{side.capitalize()} setup developing: {len(met)} of {total} conditions met "
                       f"({'; '.join(c.name for c in met)}). Waiting for: {waiting[0].name}"
                       + (f" ({waiting[0].detail})" if waiting[0].detail else "") + ".")
        premise = {k: bool(sides[k] and sides[k][0].met) for k in ("buy", "sell")}
        return {"direction": side, "ready": sig is not None, "met": len(met), "total": total, "premise": premise,
                "first_rule": {k: (sides[k][0].name if sides[k] else "") for k in ("buy", "sell")},
                "score": round(100 * len(met) / total), "summary": summary,
                "conditions": [{"name": c.name, "met": bool(c.met), "detail": c.detail} for c in conds],
                "waiting": [c.name for c in waiting],
                "invalidation": self.invalidation(1 if side == "buy" else -1, i, a, p)}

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
