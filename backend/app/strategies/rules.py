"""Rule recipes: a trading method written as data, run by one engine.

Used for methods copied from a trader's video. The AI only fills in this fixed form; it never writes
code. Every building block is an indicator the app already has, read at the close of bar i using data
up to bar i only (shift looks further back, never forward), exactly like the built-in strategies.
A recipe runs only after the owner approves it, and must pass the Strategy Lab like any strategy.
"""
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

from app.analysis.indicators import adx, atr, bollinger, ema, macd, rsi, sma
from app.strategies.base import Cond, Signal, Strategy, confirmed_swings

Indicator = Literal["close", "open", "high", "low", "ema", "sma", "rsi", "atr", "adx", "plus_di", "minus_di",
                    "macd", "macd_signal", "macd_hist", "bb_upper", "bb_middle", "bb_lower",
                    "highest_high", "lowest_low", "swing_high", "swing_low"]
DEFAULT_PERIOD = {"ema": 20, "sma": 20, "rsi": 14, "atr": 14, "adx": 14, "plus_di": 14, "minus_di": 14,
                  "bb_upper": 20, "bb_middle": 20, "bb_lower": 20, "highest_high": 20, "lowest_low": 20,
                  "swing_high": 3, "swing_low": 3}
SESSION_HOURS = {"asia": range(0, 7), "london": range(7, 16), "new_york": range(12, 21)}  # UTC hours
OPS = (">", "<", ">=", "<=", "crosses_above", "crosses_below")

LABEL = {"close": "close", "open": "open", "high": "high", "low": "low", "ema": "EMA", "sma": "SMA", "rsi": "RSI",
         "atr": "ATR", "adx": "ADX", "plus_di": "+DI", "minus_di": "-DI", "macd": "MACD line",
         "macd_signal": "MACD signal line", "macd_hist": "MACD histogram", "bb_upper": "upper Bollinger band",
         "bb_middle": "middle Bollinger band", "bb_lower": "lower Bollinger band",
         "highest_high": "highest high", "lowest_low": "lowest low", "swing_high": "last swing high",
         "swing_low": "last swing low"}
OP_TEXT = {">": "is above", "<": "is below", ">=": "is at or above", "<=": "is at or below",
           "crosses_above": "crosses above", "crosses_below": "crosses below"}


class Operand(BaseModel):
    ind: Indicator | None = None
    period: int | None = Field(None, ge=2, le=400)
    shift: int = Field(0, ge=0, le=50)  # bars back; 1 = the previous closed candle
    value: float | None = None

    @model_validator(mode="after")
    def _one(self):
        if (self.ind is None) == (self.value is None):
            raise ValueError("Each side of a rule is either an indicator or a number.")
        if self.ind in ("swing_high", "swing_low") and self.period is not None and not 2 <= self.period <= 10:
            raise ValueError("Swing width must be 2 to 10 candles.")
        if self.ind in DEFAULT_PERIOD and self.period is None:
            self.period = DEFAULT_PERIOD[self.ind]
        if self.ind not in DEFAULT_PERIOD:
            self.period = None
        return self

    def series_key(self) -> tuple:
        return (self.ind, self.period)

    def text(self) -> str:
        if self.value is not None:
            return f"{self.value:g}"
        name = LABEL[self.ind]
        if self.ind in ("highest_high", "lowest_low"):
            name = f"{name} of the last {self.period} candles"
        elif self.ind in ("swing_high", "swing_low"):
            name = f"{name} ({self.period}-candle swing)"
        elif self.period is not None:
            name = f"{self.period} {name}" if self.ind in ("ema", "sma") else f"{name}({self.period})"
        if self.shift == 1:
            name += " of the previous candle"
        elif self.shift > 1:
            name += f" {self.shift} candles ago"
        return name


class Condition(BaseModel):
    left: Operand
    op: Literal[">", "<", ">=", "<=", "crosses_above", "crosses_below"]
    right: Operand

    @model_validator(mode="after")
    def _not_two_numbers(self):
        if self.left.value is not None and self.right.value is not None:
            raise ValueError("A rule must compare at least one indicator.")
        return self

    def text(self) -> str:
        return f"{self.left.text()} {OP_TEXT[self.op]} {self.right.text()}"


class Stop(BaseModel):
    kind: Literal["atr", "swing", "pips"]
    mult: float | None = Field(None, gt=0.2, le=6)       # atr: stop = mult x ATR(14) from the entry
    width: int | None = Field(None, ge=2, le=10)          # swing: beyond the last confirmed swing
    buffer_atr: float = Field(0.1, ge=0, le=2)
    pips: float | None = Field(None, ge=3, le=300)

    @model_validator(mode="after")
    def _fields(self):
        need = {"atr": self.mult, "swing": self.width, "pips": self.pips}[self.kind]
        if need is None:
            raise ValueError({"atr": "An ATR stop needs mult.", "swing": "A swing stop needs width.",
                              "pips": "A pips stop needs pips."}[self.kind])
        return self

    def text(self) -> str:
        if self.kind == "atr":
            return f"{self.mult:g} x ATR(14) from the entry"
        if self.kind == "swing":
            return f"beyond the last {self.width}-candle swing point, plus {self.buffer_atr:g} x ATR"
        return f"{self.pips:g} pips from the entry"


class Target(BaseModel):
    """Always a take-profit: the risk engine rejects any trade without one (limits are unchanged)."""
    kind: Literal["rr"] = "rr"
    rr: float = Field(ge=0.5, le=10)


class Recipe(BaseModel):
    long: list[Condition] = Field(default_factory=list, max_length=8)
    short: list[Condition] = Field(default_factory=list, max_length=8)
    stop: Stop
    target: Target
    max_bars: int | None = Field(None, ge=1, le=500)
    sessions: list[Literal["asia", "london", "new_york"]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _complete(self):
        if not self.long and not self.short:
            raise ValueError("The method needs buy rules, sell rules, or both.")
        return self

    @field_validator("sessions")
    @classmethod
    def _uniq(cls, v):
        return list(dict.fromkeys(v))

    def operands(self) -> list[Operand]:
        return [o for c in self.long + self.short for o in (c.left, c.right) if o.ind is not None]

    def plain(self) -> dict:
        """The rules in plain English, for the owner to check."""
        exit_ = f"take profit at {self.target.rr:g} times the risk"
        if self.max_bars:
            exit_ += f"; close after {self.max_bars} candles if still open"
        return {"buy": [c.text() for c in self.long], "sell": [c.text() for c in self.short],
                "stop": self.stop.text(), "exit": exit_,
                "sessions": [s.replace("_", " ").title() for s in self.sessions] or ["Any time"]}


def _series(df: pd.DataFrame, ind: str, period: int | None, cache: dict) -> np.ndarray:
    c = df["close"]
    if ind in ("close", "open", "high", "low"):
        return df[ind].to_numpy(dtype=float)
    if ind == "ema":
        return ema(c, period).to_numpy()
    if ind == "sma":
        return sma(c, period).to_numpy()
    if ind == "rsi":
        return rsi(c, period).to_numpy()
    if ind == "atr":
        return atr(df, period).to_numpy()
    if ind in ("adx", "plus_di", "minus_di"):
        key = ("_adx", period)
        if key not in cache:
            cache[key] = adx(df, period)
        col = {"adx": "adx", "plus_di": "plus_di", "minus_di": "minus_di"}[ind]
        return cache[key][col].to_numpy()
    if ind in ("macd", "macd_signal", "macd_hist"):
        if "_macd" not in cache:
            cache["_macd"] = macd(c)
        return cache["_macd"][{"macd": "macd", "macd_signal": "signal", "macd_hist": "hist"}[ind]].to_numpy()
    if ind in ("bb_upper", "bb_middle", "bb_lower"):
        key = ("_bb", period)
        if key not in cache:
            cache[key] = bollinger(c, period)
        return cache[key][{"bb_upper": "upper", "bb_middle": "mid", "bb_lower": "lower"}[ind]].to_numpy()
    if ind == "highest_high":  # the N candles BEFORE this one, so "close breaks the highest high" can happen
        return df["high"].rolling(period).max().shift(1).to_numpy()
    if ind == "lowest_low":
        return df["low"].rolling(period).min().shift(1).to_numpy()
    if ind in ("swing_high", "swing_low"):
        key = ("_sw", period)
        if key not in cache:
            cache[key] = confirmed_swings(df, period)
        return cache[key]["sh1" if ind == "swing_high" else "sl1"]
    raise ValueError(f"Unknown indicator {ind}")


class RuleStrategy(Strategy):
    """Runs a Recipe. The Lab also tries the stop 25% tighter/wider and the target smaller/larger,
    to check that the method is not one lucky setting (same stability test as every strategy)."""

    def __init__(self, key: str, name: str, version: str, description: str, recipe: Recipe):
        grid = {"stop_scale": [0.75, 1.0, 1.25], "rr_scale": [0.75, 1.0, 1.5]}
        periods = [o.period or 0 for o in recipe.operands()] + [recipe.stop.width or 0]
        super().__init__(key, name, version, description, {"stop_scale": 1.0, "rr_scale": 1.0}, grid,
                         warmup=max(220, 3 * max(periods + [0]) + 10))
        self.recipe = recipe

    def prepare(self, df, p):
        cache: dict = {}
        a = {"o": df["open"].to_numpy(dtype=float), "h": df["high"].to_numpy(dtype=float),
             "l": df["low"].to_numpy(dtype=float), "c": df["close"].to_numpy(dtype=float),
             "atr": atr(df).to_numpy(), "hour": np.asarray(df.index.hour)}
        for o in self.recipe.operands():
            k = o.series_key()
            if k not in a:
                a[k] = _series(df, o.ind, o.period, cache)
        if self.recipe.stop.kind == "swing":
            sw = confirmed_swings(df, self.recipe.stop.width)
            a["stop_sh"], a["stop_sl"] = sw["sh1"], sw["sl1"]
        return a

    @staticmethod
    def _val(o: Operand, a: dict, i: int) -> float:
        if o.value is not None:
            return o.value
        j = i - o.shift
        return float(a[o.series_key()][j]) if j >= 0 else float("nan")

    def _holds(self, cond: Condition, a: dict, i: int) -> bool:
        x, y = self._val(cond.left, a, i), self._val(cond.right, a, i)
        if not (np.isfinite(x) and np.isfinite(y)):
            return False
        if cond.op in (">", "<", ">=", "<="):
            return {">": x > y, "<": x < y, ">=": x >= y, "<=": x <= y}[cond.op]
        if i < 1:
            return False
        px, py = self._val(cond.left, a, i - 1), self._val(cond.right, a, i - 1)
        if not (np.isfinite(px) and np.isfinite(py)):
            return False
        return (px <= py and x > y) if cond.op == "crosses_above" else (px >= py and x < y)

    def conditions(self, i, a, p):
        """Each written rule as a condition, plus the session and a usable stop (same checks as signal())."""
        r = self.recipe
        c, at = a["c"][i], a["atr"][i]
        if not (np.isfinite(c) and np.isfinite(at) and at > 0):
            return None
        out = {}
        for side, direction, conds in (("buy", 1, r.long), ("sell", -1, r.short)):
            if not conds:
                out[side] = []
                continue
            lst = []
            if r.sessions:
                lst.append(Cond(f"Inside session: {', '.join(r.sessions)}",
                                any(int(a["hour"][i]) in SESSION_HOURS[x] for x in r.sessions)))
            lst += [Cond(x.text(), self._holds(x, a, i)) for x in conds]
            if r.stop.kind == "swing":
                level = a["stop_sl"][i] if direction == 1 else a["stop_sh"][i]
                lst.append(Cond("A swing level exists for the stop", bool(np.isfinite(level) and (c - level) * direction
                                                                           + r.stop.buffer_atr * at > 0)))
            if direction == -1 and r.long and all(self._holds(x, a, i) for x in r.long):
                lst.append(Cond("Buy rules not also met", False))
            out[side] = lst
        return out

    def signal(self, i, a, p):
        r = self.recipe
        if r.sessions and not any(int(a["hour"][i]) in SESSION_HOURS[s] for s in r.sessions):
            return None
        c, at = a["c"][i], a["atr"][i]
        if not (np.isfinite(c) and np.isfinite(at) and at > 0):
            return None
        for direction, conds in ((1, r.long), (-1, r.short)):
            if not conds or not all(self._holds(x, a, i) for x in conds):
                continue
            st = r.stop
            if st.kind == "atr":
                dist = st.mult * at
            elif st.kind == "pips":
                dist = st.pips * (0.01 if c > 20 else 0.0001)  # JPY pairs quote to 2 decimals
            else:
                level = a["stop_sl"][i] if direction == 1 else a["stop_sh"][i]
                if not np.isfinite(level):
                    continue
                dist = (c - level) * direction + st.buffer_atr * at
            dist *= p.get("stop_scale", 1.0)
            if not np.isfinite(dist) or dist <= 0:
                continue
            stop = c - direction * dist
            target = c + direction * dist * r.target.rr * p.get("rr_scale", 1.0)
            return Signal(direction, stop, target, f"{self.name}: {'buy' if direction == 1 else 'sell'} rules met",
                          r.max_bars)
        return None

