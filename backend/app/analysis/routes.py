import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.analysis import conditions, scanner
from app.analysis.service import analyse_for_display, analyse_instrument
from app.auth.deps import get_current_user
from app.calendar import service as calendar
from app.core.config import get_settings
from app.db.models import ScanResult, User
from app.db.session import get_db
from app.market_data import service as market
from app.market_data.base import ProviderError, ProviderNotConfigured
from app.market_data.instruments import MAJORS, check_instrument

router = APIRouter(prefix="/api/analysis", tags=["analysis"])
_scan_cache: dict = {}  # instrument -> (monotonic time, row); shared, each user sees their own list
_scan_lock = threading.Lock()

DISCLAIMER = ("Candidates are untested ideas, not trade signals. Strategies are backtested in Phase 3, "
              "and no order can be placed in analysis-only mode.")


def _err(e: ProviderError) -> HTTPException:
    code = 503 if isinstance(e, ProviderNotConfigured) else 502
    return HTTPException(code, {"error": "provider_not_configured" if code == 503 else "provider_error", "message": str(e)})


def _prices(db=None) -> dict:
    try:
        return {p["instrument"]: p for p in market.get_prices_for(db)["prices"]}
    except ProviderError:
        return {}


def _full(db: Session, inst: str, prices: dict, now: datetime, display: bool = False) -> dict:
    a = analyse_for_display(db, inst) if display else analyse_instrument(db, inst)
    ev = calendar.event_risk(db, inst.split("_"), now)
    cond = conditions.evaluate(inst, prices.get(inst), a, ev, now)
    cands = scanner.scan(inst, a)
    return {**a, "conditions": cond, "candidates": cands, "events": ev}


@router.get("/scan")
def scan_all(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    s = get_settings()
    with _scan_lock:
        from app.market_data.watch import enabled
        now = datetime.now(timezone.utc)
        mine = enabled(db)
        todo = [i for i in mine if not (i in _scan_cache and time.monotonic() - _scan_cache[i][0] < s.display_cache_seconds)]
        if todo:
            calendar.refresh(db, now)
            prices = _prices(db)
        try:
            for inst in todo:
                r = _full(db, inst, prices, now, display=True)
                _scan_cache[inst] = (time.monotonic(), {"instrument": inst, "alignment": r["alignment"], "summary": r["summary"],
                             "biases": {t: r["timeframes"][t].get("bias") for t in ("D", "H4", "H1")},
                             "regime_h4": r["timeframes"]["H4"].get("regime", {}).get("regime"),
                             "volatility_h1": r["timeframes"]["H1"].get("volatility", {}).get("state"),
                             "conditions": r["conditions"], "candidates": r["candidates"]})
                db.add(ScanResult(instrument=inst, status=r["conditions"]["status"], alignment=r["alignment"],
                                  candidates=r["candidates"],
                                  reasons=[c for c in r["conditions"]["checks"] if c["status"] != "pass"]))
            db.commit()
        except ProviderError as e:
            raise _err(e)
        rows = [_scan_cache[i][1] for i in mine if i in _scan_cache]
        return {"generated_at": now.isoformat(), "pairs": rows, "disclaimer": DISCLAIMER,
                "calendar_connected": calendar.configured()}


@router.get("/{instrument}/ladder")
def analyse_ladder(instrument: str, tfs: str = "", db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Every timeframe from weekly down to 1-minute, on demand. M1/M5 only when asked for in `tfs`."""
    from app.analysis.service import LADDER, LADDER_DEFAULT, ladder
    try:
        inst = check_instrument(instrument)
    except ValueError as e:
        raise HTTPException(404, str(e))
    want = tuple(t.strip().upper() for t in tfs.split(",") if t.strip()) or LADDER_DEFAULT
    bad = [t for t in want if t not in LADDER]
    if bad:
        raise HTTPException(422, f"Unknown timeframe(s): {', '.join(bad)}. Use {', '.join(LADDER)}.")
    try:
        return {**ladder(db, inst, want), "disclaimer": DISCLAIMER,
                "generated_at": datetime.now(timezone.utc).isoformat()}
    except ProviderError as e:
        raise _err(e)


@router.get("/{instrument}")
def analyse(instrument: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    try:
        inst = check_instrument(instrument)
    except ValueError as e:
        raise HTTPException(404, str(e))
    now = datetime.now(timezone.utc)
    try:
        return {**_full(db, inst, _prices(db), now), "disclaimer": DISCLAIMER, "generated_at": now.isoformat()}
    except ProviderError as e:
        raise _err(e)
