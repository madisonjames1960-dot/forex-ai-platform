from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import defer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.core.audit import audit
from app.db.models import BacktestRun, Job, User
from app.db.session import get_db
from app.jobs import queue
from app.lab import diagnose, history
from app.market_data import service as market
from app.market_data.base import ProviderError
from app.market_data.instruments import CATALOGUE, MAJORS
from app.strategies import registry

router = APIRouter(prefix="/api/lab", tags=["lab"])
LAB_TIMEFRAMES = ("H1", "M15")  # each strategy is tested on its own timeframe (SLP uses 15-minute candles)


def _pairs(v: list[str]) -> list[str]:
    out = [x.upper().replace("/", "_") for x in v]
    bad = [x for x in out if x not in CATALOGUE]
    if bad or not out:
        raise ValueError(f"Unsupported pairs: {bad or 'none given'}")
    return list(dict.fromkeys(out))


class SyncIn(BaseModel):
    instruments: list[str]
    timeframe: str = "H1"
    years: float = Field(5, ge=0.5, le=10)

    @model_validator(mode="after")
    def _size(self):
        # 15-minute candles are 4x as many; cap them so the free database is not filled up
        if self.timeframe == "M15" and self.years > 3:
            raise ValueError("15-minute history: 3 years at most.")
        return self

    _p = field_validator("instruments")(lambda cls, v: _pairs(v))

    @field_validator("timeframe")
    @classmethod
    def _tf(cls, v):
        if v not in LAB_TIMEFRAMES:
            raise ValueError(f"Timeframe must be one of {LAB_TIMEFRAMES}")
        return v


class BacktestIn(BaseModel):
    strategies: list[str]
    instruments: list[str]
    timeframe: str = "H1"
    years: float = Field(5, ge=1, le=10)
    risk_pct: float = Field(0.5, gt=0, le=2)
    slippage_pips: float = Field(0.5, ge=0, le=50)  # in the instrument's pips (gold: 0.01, so $0.20 = 20 pips)
    commission_per_100k: float = Field(0.0, ge=0, le=20)
    commission_per_lot: float = Field(0.0, ge=0, le=50)  # USD per side per standard lot (gold: 100 oz)
    spread_multiplier: float = Field(1.0, ge=0.5, le=3)

    _p = field_validator("instruments")(lambda cls, v: _pairs(v))

    @field_validator("strategies")
    @classmethod
    def _s(cls, v):
        if not v:
            raise ValueError("Unknown strategies: none given")
        return list(dict.fromkeys(v))  # each key is checked against the database in the endpoint

    @field_validator("timeframe")
    @classmethod
    def _tf(cls, v):
        if v not in LAB_TIMEFRAMES:
            raise ValueError(f"Timeframe must be one of {LAB_TIMEFRAMES}")
        return v


def _no_active(db: Session, kind: str):
    if db.scalar(select(Job.id).where(Job.kind == kind, Job.status.in_(["queued", "running"]))):
        raise HTTPException(409, f"A {kind.replace('_', ' ')} job is already queued or running. Wait or cancel it.")


@router.get("/strategies")
def strategies(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"strategies": [s.info() | {"custom": registry.custom_id(s.key) is not None} for s in registry.all_for_lab(db)]}


@router.get("/data")
def data(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"coverage": [c for c in history.coverage(db) if c["timeframe"] in LAB_TIMEFRAMES]}


@router.post("/data/sync", status_code=202)
def sync(body: SyncIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        market.get_adapter()
    except ProviderError as e:
        raise HTTPException(503, {"error": "provider_not_configured", "message": str(e)})
    _no_active(db, "history_sync")
    job = queue.enqueue(db, "history_sync", body.model_dump(), user.email)
    audit(db, user.email, "lab.history_sync", job_id=job.id, instruments=body.instruments, years=body.years)
    return queue.as_dict(job)


@router.post("/backtests", status_code=202)
def start_backtest(body: BacktestIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    bad = [k for k in body.strategies if registry.get(db, k) is None]
    if bad:
        raise HTTPException(422, f"Unknown or not approved strategies: {bad}")
    _no_active(db, "backtest")
    job = queue.enqueue(db, "backtest", body.model_dump(), user.email)
    audit(db, user.email, "lab.backtest", job_id=job.id, strategies=body.strategies, instruments=body.instruments)
    return queue.as_dict(job)


@router.get("/jobs")
def jobs(limit: int = 20, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(Job).options(defer(Job.result)).order_by(Job.id.desc()).limit(min(max(limit, 1), 100))).all()
    return {"jobs": [queue.as_dict(j) for j in rows]}


@router.get("/jobs/{job_id}")
def job(job_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    j = db.get(Job, job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return queue.as_dict(j, with_result=True)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not queue.cancel(db, job_id):
        raise HTTPException(409, "Only queued or running jobs can be cancelled.")
    audit(db, user.email, "lab.job_cancelled", job_id=job_id)
    return {"cancelled": True}


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    r = db.get(BacktestRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    s = registry.get(db, r.strategy)
    return {"id": r.id, "job_id": r.job_id, "strategy": r.strategy, "strategy_name": registry.name_of(db, r.strategy),
            "description": s.description if s else "", "version": r.version, "instrument": r.instrument,
            "timeframe": r.timeframe, "period_start": r.period_start.isoformat(), "period_end": r.period_end.isoformat(),
            "params": r.params, "costs": r.costs, "verdict": r.verdict, "summary": r.summary,
            "created_at": r.created_at.isoformat(), "label": "Historical simulation - not a guarantee of future results",
            "diagnosis": diagnose.diagnose(r.summary, r.costs, r.verdict)}


@router.get("/diagnosis")
def lab_diagnosis(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Why the latest test of each strategy x instrument passed or failed: sample size, strategy logic, costs,
    overfitting or market conditions, each with its numbers. Read-only."""
    latest: dict = {}
    for r in db.scalars(select(BacktestRun).order_by(BacktestRun.id.desc())).all():
        latest.setdefault((r.strategy, r.instrument), r)
    out = diagnose.report(list(latest.values()))
    names = registry.names(db)
    for row in out["runs"]:
        row["strategy_name"] = names.get(row["strategy"], row["strategy"])
    out["runs"].sort(key=lambda x: (x["strategy"], x["instrument"]))
    return out
