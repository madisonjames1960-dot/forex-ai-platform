"""Latest USD conversion rates, filled every time live prices are read. Used to value pairs that don't
contain USD (EUR_GBP needs GBP_USD). A missing rate is never guessed: callers get None / an error."""
import threading
import time

from app.market_data.instruments import usd_pair_for

MAX_AGE_SECONDS = 15 * 60
_lock = threading.Lock()
_mids: dict[str, tuple[float, float]] = {}  # instrument -> (mid, monotonic time)


def update(quotes) -> None:
    now = time.monotonic()
    with _lock:
        for q in quotes:
            if q.bid > 0 and q.ask >= q.bid:
                _mids[q.instrument] = ((q.bid + q.ask) / 2, now)


def mids() -> dict[str, float]:
    now = time.monotonic()
    with _lock:
        return {k: v for k, (v, t) in _mids.items() if now - t <= MAX_AGE_SECONDS}


def quote_usd(currency: str) -> float | None:
    """US dollars per 1 unit of `currency`, or None when no fresh price is known."""
    if currency == "USD":
        return 1.0
    pair = usd_pair_for(currency)
    if not pair:
        return None
    px = mids().get(pair[0])
    if not px:
        return None
    return 1.0 / px if pair[1] else px


def clear() -> None:
    with _lock:
        _mids.clear()
