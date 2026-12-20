"""Trade management after entry: break-even stop, trailing stop and partial profit.

Pure rules (no database, no broker), so they are easy to test. The cycle applies the result through the broker.
Golden rule: a stop is only ever moved to LESS risk, never further away, and never to the wrong side of price.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Manage:
    be_at_r: float = 0.0       # move stop to entry once price has been this many R in profit (0 = off)
    trail_atr: float = 0.0     # keep the stop this many ATRs behind the best price (0 = off)
    partial_at_r: float = 0.0  # take part of the trade off at this many R (0 = off)
    partial_pct: float = 50.0  # how much to take off

    @property
    def on(self) -> bool:
        return bool(self.be_at_r or self.trail_atr or self.partial_at_r)


BE_BUFFER_R = 0.05  # break-even stop sits a little past entry so costs don't turn it into a small loss


@dataclass
class Action:
    new_stop: float | None = None
    partial_fraction: float | None = None
    notes: tuple = ()


def plan(direction: int, entry: float, initial_stop: float, stop: float, price: float, best: float,
         atr: float | None, cfg: Manage, partial_taken: bool, min_gap: float = 0.0) -> Action:
    """direction +1/-1; price = where we could exit now; best = best exit price since entry;
    min_gap = closest a stop may sit to the current price (e.g. the broker's minimum distance)."""
    d = direction
    risk = abs(entry - initial_stop)
    if risk <= 0 or not cfg.on:
        return Action()
    best_r = (best - entry) * d / risk
    now_r = (price - entry) * d / risk
    candidates, notes = [], []
    if cfg.be_at_r and best_r >= cfg.be_at_r:
        candidates.append((entry + d * BE_BUFFER_R * risk, f"break-even (reached +{cfg.be_at_r}R)"))
    start_r = cfg.be_at_r or 1.0  # trailing starts once the trade is safe (at break-even level, else +1R)
    if cfg.trail_atr and atr and atr > 0 and best_r >= start_r:
        candidates.append((best - d * cfg.trail_atr * atr, f"trailing {cfg.trail_atr}x ATR behind the best price"))
    new_stop = None
    for level, why in candidates:
        tighter = (level - (stop if new_stop is None else new_stop)) * d > 0
        valid = (price - level) * d > max(min_gap, 0.0)  # still on the safe side of the current price
        if tighter and valid:
            new_stop, reason = level, why
    if new_stop is not None:
        notes.append(f"Stop moved to {new_stop:.6g}: {reason}.")
    frac = None
    if cfg.partial_at_r and not partial_taken and now_r >= cfg.partial_at_r:
        frac = max(0.05, min(0.95, cfg.partial_pct / 100))
        notes.append(f"Took {round(frac * 100)}% off at +{now_r:.2f}R.")
    return Action(new_stop, frac, tuple(notes))
