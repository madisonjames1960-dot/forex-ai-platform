from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_owner
from app.core.audit import audit
from app.db.models import User
from app.db.session import get_db
from app.market_data import service
from app.market_data.base import ProviderError, ProviderNotConfigured
from app.market_data.instruments import MAJORS, TIMEFRAMES, check_instrument, display_name
from app.market_data.sessions import session_status

router = APIRouter(prefix="/api/market", tags=["market"])


def _provider_http_error(e: ProviderError) -> HTTPException:
    code = 503 if isinstance(e, ProviderNotConfigured) else 502
    return HTTPException(code, {"error": "provider_not_configured" if code == 503 else "provider_error",
                                "message": str(e)})


@router.get("/instruments")
def instruments(_: User = Depends(get_current_user)):
    return {"instruments": [{"instrument": i, "name": display_name(i)} for i in MAJORS],
            "timeframes": list(TIMEFRAMES)}


@router.get("/prices")
def prices(_: User = Depends(get_current_user)):
    try:
        return service.get_prices()
    except ProviderError as e:
        raise _provider_http_error(e)


@router.get("/candles/{instrument}")
def candles(instrument: str, tf: str = Query("H1"), count: int = Query(300, ge=20, le=2000),
            db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    try:
        inst = check_instrument(instrument)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if tf not in TIMEFRAMES:
        raise HTTPException(422, f"Timeframe must be one of {', '.join(TIMEFRAMES)}")
    try:
        return service.get_candles(db, inst, tf, count)
    except ProviderError as e:
        raise _provider_http_error(e)


@router.get("/sessions")
def sessions(_: User = Depends(get_current_user)):
    return session_status(datetime.now(timezone.utc))


@router.post("/provider/test")
def test_provider(db: Session = Depends(get_db), user: User = Depends(require_owner)):
    try:
        result = service.get_adapter().test_connection()
    except ProviderError as e:
        audit(db, user.email, "provider.test_failed", reason=str(e))
        raise _provider_http_error(e)
    audit(db, user.email, "provider.test_ok", environment=result.get("environment"))
    return result


_watch_cache: dict = {"at": 0.0, "data": None}


@router.get("/watchlist")
def watchlist(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Live price + change since the trading day opened + last 48 hourly closes, for each pair. Cached 60s."""
    import time
    if _watch_cache["data"] and time.monotonic() - _watch_cache["at"] < 60:
        rows = _watch_cache["data"]
    else:
        rows = []
        try:
            for inst in MAJORS:
                h1 = service.get_candles(db, inst, "H1", 48)
                d1 = service.get_candles(db, inst, "D", 2)
                day_open = d1["candles"][-1]["open"] if d1["candles"] else None
                rows.append({"instrument": inst, "day_open": day_open,
                             "spark": [c["close"] for c in h1["candles"]],
                             "day_high": d1["candles"][-1]["high"] if d1["candles"] else None,
                             "day_low": d1["candles"][-1]["low"] if d1["candles"] else None,
                             "live": h1["live"] and d1["live"]})
        except ProviderError as e:
            raise _provider_http_error(e)
        _watch_cache.update(at=time.monotonic(), data=rows)
    try:
        prices = {p["instrument"]: p for p in service.get_prices()["prices"]}
    except ProviderError as e:
        raise _provider_http_error(e)
    out = []
    for r in rows:
        p = prices.get(r["instrument"])
        mid = p["mid"] if p else None
        chg = round((mid / r["day_open"] - 1) * 100, 3) if mid and r["day_open"] else None
        out.append({**r, "name": display_name(r["instrument"]), "bid": p and p["bid"], "ask": p and p["ask"], "mid": mid,
                    "spread_pips": p and p["spread_pips"], "stale": p["stale"] if p else True,
                    "market_open": p["market_open"] if p else None, "change_pct": chg})
    return {"pairs": out}
