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
def instruments(all: bool = False, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """The user's own list, or (all=true) every instrument with prices: for Lab tests and watching, which are not
    permission to trade."""
    from app.market_data.watch import enabled
    if all:
        from app.trading.watch import watched
        names = watched(db)
    else:
        names = enabled(db)
    return {"instruments": [{"instrument": i, "name": display_name(i)} for i in names],
            "timeframes": list(TIMEFRAMES)}


@router.get("/prices")
def prices(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    try:
        return service.get_prices_for(db)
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
        prices = {p["instrument"]: p for p in service.get_prices_for(db)["prices"]}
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
    enabled: list[str] = Field(min_length=1, max_length=60)  # every catalogue instrument may be chosen


def _instrument_rows(db: Session) -> dict:
    from app.brokers import service as brokers
    from app.market_data import specs
    from app.market_data.instruments import CATALOGUE, KINDS
    from app.market_data.watch import chosen
    server = specs.stored(db, specs.SERVER_KEY)
    acct = brokers.active_account(db)
    broker_rows = specs.stored(db, f"account:{acct.id}") if acct else {}
    mine = set(chosen(db))
    passed, live = _trade_readiness(db)
    feed_extra = set(service.broker_feed(db)[1])
    out = []
    for sym, ins in CATALOGUE.items():
        b = broker_rows.get(sym)
        sv = server.get(sym)
        broker_ok = None if not acct or not b else b.available
        priced = (sv.available if sv else sym in MAJORS) or (sym in feed_extra)
        out.append({"instrument": sym, "name": display_name(sym), "kind": ins.kind, "kind_label": KINDS[ins.kind],
                    "enabled": sym in mine, "pip": ins.pip, "typical_spread_pips": ins.typical_spread_pips,
                    "max_spread_pips": ins.max_spread_pips, "broker_dependent": ins.broker_dependent,
                    "priced": priced, "price_source": "data" if (sv.available if sv else sym in MAJORS) else ("broker" if priced else None),
                    "broker": None if not acct else ({"available": b.available, "symbol": b.broker_symbol, "specs": b.specs,
                                                      "checked_at": b.refreshed_at.isoformat()} if b else None),
                    "passed_strategies": passed.get(sym, 0), "bot_on": live.get(sym, 0),
                    **_trade_status(sym in mine, priced, broker_ok, acct.label if acct else None,
                                    passed.get(sym, 0), live.get(sym, 0))})
    return {"instruments": out, "kinds": KINDS, "active_account": acct.label if acct else None,
            "server_checked_at": min((r.refreshed_at for r in server.values()), default=None),
            "note": "Specs come from your broker when known. BTC/USD only appears where the broker lists it."}


def _trade_readiness(db: Session) -> tuple[dict, dict]:
    """Per instrument: how many strategies passed the Lab (latest run 'promising', same version, not rejected as
    fitted to the past) and how many the bot is switched on for."""
    from sqlalchemy import select
    from app.db.models import BacktestRun, StrategyDeployment
    from app.strategies import registry
    latest: dict = {}
    for r in db.scalars(select(BacktestRun).order_by(BacktestRun.id.desc())).all():
        latest.setdefault((r.strategy, r.instrument), r)
    passed: dict[str, int] = {}
    for (key, inst), r in latest.items():
        s = registry.get(db, key)
        reject = ((r.summary or {}).get("recommendation") or {}).get("action") == "reject"
        if r.verdict == "promising" and s is not None and s.version == r.version and not reject:
            passed[inst] = passed.get(inst, 0) + 1
    live: dict[str, int] = {}
    for d in db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True))).all():
        live[d.instrument] = live.get(d.instrument, 0) + 1
    return passed, live


def _trade_status(chosen: bool, priced: bool, broker_ok: bool | None, broker_label: str | None,
                  passed: int, bot_on: int) -> dict:
    """The one plain reason a pair can or can't be traded by the bot right now (first blocker wins)."""
    if not priced:
        return {"status": "no_prices", "reason": "Neither the platform's price feed nor your broker account in use offers "
                                                 "this one, so it can't be watched or traded. If another broker of yours "
                                                 "has it (Capital.com or MetaTrader), pick that account on the Trading page."}
    if broker_ok is False:
        return {"status": "broker", "reason": f"{broker_label or 'Your broker'} doesn't offer this one."}
    if not chosen:
        return {"status": "off", "reason": "Switched off in your list. Tick it and save to use it."}
    if bot_on:
        return {"status": "trading", "reason": f"The bot is on for {bot_on} strateg{'y' if bot_on == 1 else 'ies'} here."}
    if passed:
        return {"status": "ready", "reason": f"{passed} strateg{'y' if passed == 1 else 'ies'} passed the Lab here. "
                                             "Switch the bot on for it on the Trading page."}
    return {"status": "needs_lab", "reason": "No strategy has passed a Lab test on this pair yet. You can still switch "
                                            "one on by your choice on the Trading page (paper and demo only), or "
                                            "test it on the Lab page."}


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
