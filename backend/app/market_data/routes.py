from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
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
def instruments(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.market_data.watch import enabled
    return {"instruments": [{"instrument": i, "name": display_name(i)} for i in enabled(db)],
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


_watch_cache: dict = {}  # instrument -> (monotonic time, row), shared by all users


@router.get("/watchlist")
def watchlist(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Live price + change since the trading day opened + last 48 hourly closes, for each pair. Cached 60s."""
    import time
    from app.market_data.watch import enabled
    mine = enabled(db)
    if True:
        try:
            for inst in [i for i in mine if not (i in _watch_cache and time.monotonic() - _watch_cache[i][0] < 60)]:
                h1 = service.get_candles(db, inst, "H1", 48)
                d1 = service.get_candles(db, inst, "D", 2)
                day_open = d1["candles"][-1]["open"] if d1["candles"] else None
                _watch_cache[inst] = (time.monotonic(), {"instrument": inst, "day_open": day_open,
                             "spark": [c["close"] for c in h1["candles"]],
                             "day_high": d1["candles"][-1]["high"] if d1["candles"] else None,
                             "day_low": d1["candles"][-1]["low"] if d1["candles"] else None,
                             "live": h1["live"] and d1["live"]})
        except ProviderError as e:
            raise _provider_http_error(e)
        rows = [_watch_cache[i][1] for i in mine if i in _watch_cache]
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



# ---------------- instruments: catalogue, broker availability and real specs ----------------

class InstrumentsIn(BaseModel):
    enabled: list[str] = Field(min_length=1, max_length=20)


def _instrument_rows(db: Session) -> dict:
    from app.brokers import service as brokers
    from app.market_data import specs
    from app.market_data.instruments import CATALOGUE, KINDS
    from app.market_data.watch import chosen
    server = specs.stored(db, specs.SERVER_KEY)
    acct = brokers.active_account(db)
    broker_rows = specs.stored(db, f"account:{acct.id}") if acct else {}
    mine = set(chosen(db))
    out = []
    for sym, ins in CATALOGUE.items():
        b = broker_rows.get(sym)
        sv = server.get(sym)
        out.append({"instrument": sym, "name": display_name(sym), "kind": ins.kind, "kind_label": KINDS[ins.kind],
                    "enabled": sym in mine, "pip": ins.pip, "typical_spread_pips": ins.typical_spread_pips,
                    "max_spread_pips": ins.max_spread_pips, "broker_dependent": ins.broker_dependent,
                    "priced": (sv.available if sv else sym in MAJORS),
                    "broker": None if not acct else ({"available": b.available, "symbol": b.broker_symbol, "specs": b.specs,
                                                      "checked_at": b.refreshed_at.isoformat()} if b else None)})
    return {"instruments": out, "kinds": KINDS, "active_account": acct.label if acct else None,
            "server_checked_at": min((r.refreshed_at for r in server.values()), default=None),
            "note": "Specs come from your broker when known. BTC/USD only appears where the broker lists it."}


@router.get("/catalogue")
def list_instruments(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return _instrument_rows(db)


@router.put("/catalogue")
def set_instruments(body: InstrumentsIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.core.audit import audit
    from app.market_data.instruments import CATALOGUE
    from app.trading import state as st
    wanted = list(dict.fromkeys(x.upper().replace("/", "_") for x in body.enabled))
    bad = [x for x in wanted if x not in CATALOGUE]
    if bad:
        raise HTTPException(422, f"Unknown instruments: {', '.join(bad)}")
    rs = st.risk_settings(db)
    before = list(rs.enabled_instruments or [])
    rs.enabled_instruments = wanted
    rs.updated_by = user.email
    db.commit()
    audit(db, user.email, "instruments.changed", added=sorted(set(wanted) - set(before)), removed=sorted(set(before) - set(wanted)))
    return _instrument_rows(db)


@router.post("/catalogue/refresh")
def refresh_instruments(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Read the broker's instrument list and contract specs again now."""
    from app.brokers import service as brokers
    from app.market_data import service as svc, specs
    problems = []
    try:
        specs.discover_server(db, force=True)
    except Exception as e:  # noqa: BLE001
        problems.append(f"Data account: {e}")
    acct = brokers.active_account(db)
    if acct:
        try:
            specs.discover_account(db, acct.id, brokers.broker_for_account(db, acct), force=True)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            problems.append(f"{acct.label or 'Broker'}: {e}")
    svc.clear_quote_cache()
    return _instrument_rows(db) | {"problems": problems}
