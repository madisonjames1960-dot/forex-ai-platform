"""Market data service: talks to the adapter, validates, stores, and caches."""
import logging
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Candle, DataQualityEvent
from app.market_data.adapters.oanda import OandaAdapter
from app.market_data.base import MarketDataAdapter, ProviderNotConfigured
from app.market_data import rates
from app.market_data.instruments import ALL, MAJORS, TIMEFRAMES, display_name, pip_size
from app.market_data.validation import quote_status, validate_bars

log = logging.getLogger(__name__)

_adapter: MarketDataAdapter | None = None
_adapter_lock = threading.Lock()


def get_adapter() -> MarketDataAdapter:
    """Return the configured provider. Raises ProviderNotConfigured if none is set up."""
    global _adapter
    with _adapter_lock:
        if _adapter is None:
            s = get_settings()
            if not s.oanda_configured:
                raise ProviderNotConfigured("No market data provider connected. Add your OANDA practice token and account ID.")
            _adapter = OandaAdapter(s.oanda_api_token, s.oanda_account_id, s.oanda_environment)
        return _adapter


def set_adapter(adapter: MarketDataAdapter | None) -> None:
    """Used by tests and by provider re-configuration."""
    global _adapter
    with _adapter_lock:
        _adapter = adapter


class _QuoteCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.fetched_at = 0.0
        self.data: list | None = None


_quote_cache = _QuoteCache()


def clear_quote_cache() -> None:
    _feed_cache.clear()
    _feed_failed.clear()
    with _quote_cache.lock:
        _quote_cache.fetched_at, _quote_cache.data = 0.0, None
    _instr["list"], _instr["at"] = None, 0.0
    rates.clear()


_instr = {"list": None, "at": 0.0}


def priced_instruments() -> list[str]:
    """Catalogue instruments the platform's data account offers (re-read hourly); majors until known."""
    if _instr["list"] is None or time.monotonic() - _instr["at"] > 3600:
        from sqlalchemy.orm import Session as _S

        from app.db.session import get_engine
        from app.market_data.specs import server_instruments
        try:
            with _S(get_engine(), expire_on_commit=False) as db:
                _instr["list"] = server_instruments(db)
        except Exception:
            _instr["list"] = list(MAJORS)
        _instr["at"] = time.monotonic()
    return _instr["list"]


# ---------------- the user's own broker as a price source ----------------
# The platform's OANDA data account prices everything it offers, for everyone. When a user's active broker account
# offers an instrument that the data account doesn't (gold at some brokers, for example), that user's prices and
# candles for it come from their own broker. Instruments the data account prices never change source.

_feed_cache: dict[int, tuple[float, list]] = {}  # broker account id -> (time, quotes)
_feed_failed: dict[int, float] = {}  # broker account id -> time of the last failure (skip for a minute)


def broker_feed(db: Session):
    """(feed, instruments) from the signed-in user's active broker account, or (None, []) if there's none."""
    try:
        from app.brokers import service as brokers
        from app.market_data import specs
        from app.trading import state as st
        name = st.system_state(db).broker
        if name in brokers.SIMULATED:  # no trading account in use: borrow prices from a connected Capital.com/MetaTrader one
            acct = brokers.price_account(db)
        else:
            acct = brokers.active_account(db)
        if acct is None or time.monotonic() - _feed_failed.get(acct.id, -1e9) < 60:
            return None, []
        if acct.kind not in ("capital", "metaapi", "exness"):  # brokers whose own prices this platform can read
            return None, []
        feed = brokers.broker_for_account(db, acct)
        rows = specs.stored(db, f"account:{acct.id}")
        if not rows:  # first use of this account: read what it offers (then once a day)
            rows = specs.discover_account(db, acct.id, feed)
        have = set(priced_instruments())
        extra = [i for i, r in rows.items() if r.available and i not in have]
        if not extra:
            return None, []
        feed.feed_key = acct.id
        return feed, [i for i in ALL if i in extra]
    except Exception:  # never let the user's broker stop the platform's own prices
        db.rollback()
        return None, []


def _mark_feed_failed(feed) -> None:
    _feed_failed[getattr(feed, "feed_key", 0)] = time.monotonic()


def get_prices_for(db: Session | None) -> dict:
    """The platform's prices, plus the user's own broker's prices for instruments only that broker offers."""
    out = get_prices()
    if db is None:
        return out
    feed, extra = broker_feed(db)
    if not feed:
        return out
    s = get_settings()
    key = feed.feed_key
    got = _feed_cache.get(key)
    if got and time.monotonic() - got[0] < s.price_cache_seconds:
        quotes = got[1]
    else:
        try:
            quotes = feed.get_quotes(extra)
        except Exception:
            _mark_feed_failed(feed)
            return out
        _feed_cache[key] = (time.monotonic(), quotes)
        rates.update(quotes)
    now = datetime.now(timezone.utc)
    have = {r["instrument"] for r in out["prices"]}
    rows = list(out["prices"])
    for q in quotes:
        if q.instrument in have:
            continue
        st = quote_status(q, now, s.price_stale_seconds)
        rows.append({"instrument": q.instrument, "name": display_name(q.instrument), "bid": q.bid, "ask": q.ask,
                     "mid": round((q.bid + q.ask) / 2, 6), "spread_pips": round((q.ask - q.bid) / pip_size(q.instrument), 1),
                     "time": q.time.isoformat(), "tradeable": q.tradeable, **st,
                     "quote_usd": rates.quote_usd(q.instrument.split("_")[1]) if q.instrument.split("_")[1] != "USD" else 1.0,
                     "source": getattr(feed, "title", "your broker")})
    return out | {"prices": rows}


def adapter_for(db: Session | None, instrument: str):
    """Where this instrument's candles come from for this user: the data account, or their own broker."""
    if db is not None:
        feed, extra = broker_feed(db)  # only instruments the data account doesn't price
        if feed and instrument in extra:
            return feed
    return get_adapter()


def get_prices() -> dict:
    s = get_settings()
    with _quote_cache.lock:
        if _quote_cache.data is not None and time.monotonic() - _quote_cache.fetched_at < s.price_cache_seconds:
            quotes = _quote_cache.data
        else:
            wanted = priced_instruments()
            try:
                quotes = get_adapter().get_quotes(wanted)
            except Exception:
                if wanted == list(MAJORS):
                    raise
                quotes = get_adapter().get_quotes(MAJORS)  # never lose the majors because of an extra instrument
            _quote_cache.data, _quote_cache.fetched_at = quotes, time.monotonic()
            rates.update(quotes)
    now = datetime.now(timezone.utc)
    rows = []
    for q in quotes:
        st = quote_status(q, now, s.price_stale_seconds)
        rows.append({
            "instrument": q.instrument, "name": display_name(q.instrument),
            "bid": q.bid, "ask": q.ask, "mid": round((q.bid + q.ask) / 2, 6),
            "spread_pips": round((q.ask - q.bid) / pip_size(q.instrument), 1),
            "time": q.time.isoformat(), "tradeable": q.tradeable, **st,
            "quote_usd": rates.quote_usd(q.instrument.split("_")[1]) if q.instrument.split("_")[1] != "USD" else 1.0,
        })
    missing = [i for i in MAJORS if i not in {r["instrument"] for r in rows}]
    return {"source": get_adapter().name, "server_time": now.isoformat(), "prices": rows, "missing": missing}


def store_bars(db: Session, instrument: str, granularity: str, bars, source: str) -> None:
    """Upsert candles. A known spread is never overwritten by an unknown one."""
    if not bars:
        return
    for i in range(0, len(bars), 1000):  # keep statements a sensible size
        chunk = bars[i:i + 1000]
        rows = [dict(instrument=instrument, granularity=granularity, time=b.time, open=b.open, high=b.high,
                     low=b.low, close=b.close, volume=b.volume, complete=b.complete, source=source,
                     spread=getattr(b, "spread", None)) for b in chunk]
        stmt = insert(Candle).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["instrument", "granularity", "time"],
            set_={k: stmt.excluded[k] for k in ("open", "high", "low", "close", "volume", "complete", "source")}
            | {"fetched_at": datetime.now(timezone.utc),
               "spread": func.coalesce(stmt.excluded.spread, Candle.spread)},
        )
        db.execute(stmt)
    db.commit()


_store = store_bars


def _from_db(db: Session, instrument: str, granularity: str, count: int) -> list[dict]:
    rows = db.scalars(
        select(Candle).where(Candle.instrument == instrument, Candle.granularity == granularity)
        .order_by(Candle.time.desc()).limit(count)
    ).all()
    return [_bar_dict(r.time, float(r.open), float(r.high), float(r.low), float(r.close), r.volume, r.complete)
            for r in reversed(rows)]


def _bar_dict(t, o, h, l, c, v, complete) -> dict:
    return {"time": int(t.timestamp()), "open": o, "high": h, "low": l, "close": c, "volume": v, "complete": complete}


def get_candles(db: Session, instrument: str, granularity: str, count: int, store_last: int | None = None) -> dict:
    """Fetch fresh candles. If the provider fails, fall back to stored candles and say so clearly.
    store_last: save only the newest N candles (callers that fetch the same long history every minute)."""
    from app.market_data.base import ProviderError

    adapter = adapter_for(db, instrument)  # raises if not configured - we never serve data without a provider set up
    failed = None
    try:
        bars = adapter.get_candles(instrument, granularity, count)
    except Exception as e:
        broker = hasattr(adapter, "feed_key")  # the user's own broker
        if not isinstance(e, ProviderError) and not broker:
            raise
        failed = e
        if broker:
            _mark_feed_failed(adapter)
            log.warning("broker candles failed for %s %s: %s", instrument, granularity, e)
            try:  # the platform's own data account may carry it too: live prices beat stored ones
                platform = get_adapter()
                bars = platform.get_candles(instrument, granularity, count)
                adapter, failed = platform, None
            except Exception as e2:
                log.warning("platform candles also failed for %s %s: %s", instrument, granularity, e2)
    if failed is not None:
        cached = _from_db(db, instrument, granularity, count)
        return {"instrument": instrument, "granularity": granularity, "source": "database_cache",
                "live": False, "warning": f"Live fetch failed: {failed} Showing last stored candles.",
                "candles": cached, "quality": None}

    clean, report = validate_bars(bars, TIMEFRAMES[granularity])
    for g in report.gaps[:20]:
        db.add(DataQualityEvent(instrument=instrument, granularity=granularity, kind="gap", detail=g))
    if report.bad_bars_removed:
        db.add(DataQualityEvent(instrument=instrument, granularity=granularity, kind="bad_ohlc",
                                detail=f"{report.bad_bars_removed} bars removed"))
    _store(db, instrument, granularity, clean[-store_last:] if store_last else clean, getattr(adapter, "name", "broker")[:20])
    return {"instrument": instrument, "granularity": granularity, "source": getattr(adapter, "name", "broker"), "live": True,
            "warning": None, "candles": [_bar_dict(b.time, b.open, b.high, b.low, b.close, b.volume, b.complete)
                                         for b in clean],
            "quality": report.as_dict()}
