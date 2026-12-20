"""Market data service: talks to the adapter, validates, stores, and caches."""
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
from app.market_data.instruments import MAJORS, TIMEFRAMES, display_name, pip_size
from app.market_data.validation import quote_status, validate_bars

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


def get_candles(db: Session, instrument: str, granularity: str, count: int) -> dict:
    """Fetch fresh candles. If the provider fails, fall back to stored candles and say so clearly."""
    from app.market_data.base import ProviderError

    adapter = get_adapter()  # raises if not configured - we never serve data without a provider set up
    try:
        bars = adapter.get_candles(instrument, granularity, count)
    except ProviderError as e:
        cached = _from_db(db, instrument, granularity, count)
        return {"instrument": instrument, "granularity": granularity, "source": "database_cache",
                "live": False, "warning": f"Live fetch failed: {e} Showing last stored candles.",
                "candles": cached, "quality": None}

    clean, report = validate_bars(bars, TIMEFRAMES[granularity])
    for g in report.gaps[:20]:
        db.add(DataQualityEvent(instrument=instrument, granularity=granularity, kind="gap", detail=g))
    if report.bad_bars_removed:
        db.add(DataQualityEvent(instrument=instrument, granularity=granularity, kind="bad_ohlc",
                                detail=f"{report.bad_bars_removed} bars removed"))
    _store(db, instrument, granularity, clean, adapter.name)
    return {"instrument": instrument, "granularity": granularity, "source": adapter.name, "live": True,
            "warning": None, "candles": [_bar_dict(b.time, b.open, b.high, b.low, b.close, b.volume, b.complete)
                                         for b in clean],
            "quality": report.as_dict()}
