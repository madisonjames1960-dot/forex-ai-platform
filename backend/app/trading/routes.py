from datetime import datetime, timedelta, timezone
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.backtest.metrics import session_of
from app.core.audit import audit
from app.core.config import get_settings
from app.db.models import BacktestRun, Decision, EquitySnapshot, Position, StrategyDeployment, User
from app.db.session import get_db
from app.execution.broker import PaperBroker
from app.market_data.instruments import CATALOGUE, MAJORS, lots
from app.market_data.sessions import SESSIONS
from app.strategies import registry
from app.trading import ideas as ideas_mod
from app.trading import state as st
from app.trading.cycle import _quotes, run_cycle
from app.trading.odds import tested_odds

router = APIRouter(tags=["trading"])
RUNNER_STALE_SECONDS = 180

from app.trading.memory import exit_quality  # noqa: E402


def _pos(p: Position, quotes: dict | None = None) -> dict:
    d = {"id": p.id, "simulated": p.simulated, "broker": p.broker, "broker_trade_id": p.broker_trade_id, "strategy": p.strategy, "version": p.version, "instrument": p.instrument,
         "direction": p.direction, "units": p.units, "entry_price": float(p.entry_price), "stop": float(p.stop),
         "target": None if p.target is None else float(p.target), "risk_usd": float(p.risk_usd), "reason": p.reason,
         "status": p.status, "opened_at": p.opened_at.isoformat(),
         "closed_at": p.closed_at.isoformat() if p.closed_at else None,
         "exit_price": None if p.exit_price is None else float(p.exit_price), "exit_reason": p.exit_reason,
         "pnl_usd": None if p.pnl_usd is None else float(p.pnl_usd), "r": None if p.r is None else float(p.r),
         "mfe_pips": float(p.mfe_pips), "mae_pips": float(p.mae_pips), "cost_usd": float(p.cost_usd),
         "initial_stop": None if p.initial_stop is None else float(p.initial_stop),
         "partial_pnl_usd": float(p.partial_pnl_usd or 0), "manage_note": p.manage_note,
         "memory": p.memory, "exit_quality": exit_quality(p)}
    if quotes is not None and p.status == "open":
        u = st.unrealised(p, quotes)
        d["unrealised_usd"] = None if u is None else round(u, 2)
    return d


def _decision(x: Decision) -> dict:
    return {"id": x.id, "time": x.created_at.isoformat(), "strategy": x.strategy, "instrument": x.instrument,
            "bar_time": x.bar_time.isoformat(), "direction": x.direction, "outcome": x.outcome, "reason": x.reason,
            "proposal": x.proposal, "checks": x.checks, "position_id": x.position_id,
            "ai_decision": x.ai_decision, "ai_record": x.ai_record}


def _latest_runs(db: Session) -> dict:
    rows = db.scalars(select(BacktestRun).order_by(BacktestRun.id.desc())).all()
    latest = {}
    for r in rows:
        latest.setdefault((r.strategy, r.instrument), r)
    return latest


# ---------------- overview ----------------

@router.get("/api/trading/overview")
def overview(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    quotes, err = _quotes(db)
    sysrow = st.system_state(db)
    summary, broker_live_error = None, None
    from app.brokers.service import is_real, label_for
    if is_real(sysrow.broker):
        from app.execution.oanda_broker import BrokerError
        from app.trading.cycle import make_broker
        try:
            summary = make_broker(db).summary()
        except BrokerError as e:
            broker_live_error = str(e)
    _, info = st.account_state(db, quotes, now, summary)
    hb = sysrow.runner_heartbeat_at
    age = (now - hb).total_seconds() if hb else None
    open_pos = db.scalars(select(Position).where(Position.status == "open").order_by(Position.id.desc())).all()
    deps = db.scalars(select(StrategyDeployment).order_by(StrategyDeployment.id)).all()
    names = registry.names(db)
    return {
        "account": info, "price_error": err,
        "controls": {"mode": sysrow.mode, "new_trades_enabled": sysrow.new_trades_enabled, "emergency_stop": sysrow.emergency_stop},
        "runner": {"last_seen": hb.isoformat() if hb else None, "seconds_ago": None if age is None else round(age),
                   "running": age is not None and age < RUNNER_STALE_SECONDS, "message": sysrow.runner_message,
                   "auto_run_on": bool(sysrow.auto_run_on) and get_settings().auto_trading_allowed,
                   "auto_run_available": get_settings().run_worker,
                   "auto_run_locked": not get_settings().auto_trading_allowed,
                   "auto_run_minutes": get_settings().auto_run_minutes},
        "open_positions": [_pos(p, quotes) for p in open_pos],
        "broker": {"name": sysrow.broker, "real_broker": sysrow.broker not in ("paper", "signals"),
                   "last_ok": sysrow.broker_ok_at.isoformat() if sysrow.broker_ok_at else None,
                   "error": broker_live_error or sysrow.broker_error, "reconcile_issues": sysrow.reconcile_issues or []},
        "deployments": [{"id": d.id, "strategy": d.strategy, "strategy_name": names.get(d.strategy, d.strategy),
                         "version": d.version, "instrument": d.instrument, "enabled": d.enabled, "params": d.params,
                         "ai_review": d.ai_review,
                         "backtest_run_id": d.backtest_run_id, "owner_choice": bool(d.owner_choice),
                         "last_bar_time": d.last_bar_time.isoformat() if d.last_bar_time else None} for d in deps],
        "label": label_for(sysrow.broker),
    }


class AutoRunIn(BaseModel):
    on: bool


@router.put("/api/trading/auto-run")
def set_auto_run(body: AutoRunIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The signed-in user's own Start/Stop switch: while on, the server runs this user's trading cycle every few
    minutes by itself, even with the site closed. It changes only this user's account."""
    s = get_settings()
    if body.on and not s.run_worker:
        raise HTTPException(409, "This server can't run trading by itself.")
    from app.system import autorun
    if body.on and not autorun.allowed():
        raise HTTPException(409, autorun.LOCKED)
    sysrow = st.system_state(db)
    if bool(sysrow.auto_run_on) != body.on:
        sysrow.auto_run_on = body.on
        sysrow.auto_run_changed_at = datetime.now(timezone.utc)
        db.commit()
        audit(db, user.email, "trading.auto_run", on=body.on)
        autorun.poke()
    return {"on": bool(sysrow.auto_run_on), "minutes": s.auto_run_minutes,
            "changed_at": sysrow.auto_run_changed_at.isoformat() if sysrow.auto_run_changed_at else None}


@router.post("/api/trading/cycle")
def cycle_now(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    out = run_cycle(db)
    audit(db, user.email, "trading.cycle_manual")
    return out


# ---------------- watchlist ----------------

@router.get("/api/watchlist")
def watchlist(all: bool = False, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Every strategy on every supported instrument: rules met and pending, market, stage, and for complete setups
    the full trade check. Detection only. score = share of a strategy's entry rules met, not a chance of winning."""
    from app.trading import watch
    items, counts = watch.listing(db, _latest_runs(db), include_quiet=all)
    newest = max((i["updated_at"] for i in items), default=None)
    return {"items": items, "counts": counts, "stages": watch.STAGES, "updated_at": newest,
            "instruments": watch.watched(db),
            "note": "Score = how many of the strategy's own entry rules are met now. It is not a chance of winning."}


@router.post("/api/watchlist/scan")
def watchlist_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.execution.oanda_broker import BrokerError
    from app.trading import watch
    from app.trading.cycle import broker_check, make_broker
    now = datetime.now(timezone.utc)
    quotes, _err = _quotes(db)
    try:
        broker = make_broker(db)
        summary, ok, note, _n = broker_check(db, broker, now)
    except BrokerError as e:
        broker, summary, ok, note = None, None, False, f"Broker: {e}"
    try:
        out = watch.scan(db, broker, quotes, now, summary, ok, note, force=True)
    finally:
        if hasattr(broker, "close_session"):
            broker.close_session()
    audit(db, user.email, "watchlist.scan", **{k: v for k, v in out.items() if k != "seconds"})
    return out


# ---------------- deployments ----------------

@router.get("/api/trading/eligible")
def eligible(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    out = []
    for (key, inst), r in _latest_runs(db).items():
        s = registry.get(db, key)
        overfit_reject = ((r.summary or {}).get("recommendation") or {}).get("action") == "reject"
        ok = r.verdict == "promising" and s is not None and s.version == r.version and not overfit_reject
        out.append({"strategy": key, "strategy_name": registry.name_of(db, key), "instrument": inst, "run_id": r.id,
                    "verdict": r.verdict, "version": r.version, "eligible": ok, "tested": tested_odds(r),
                    "why_not": None if ok else ("This learned method is not approved right now." if s is None
                                                 else "Strategy changed since this test; re-run it." if s.version != r.version
                                                 else "Lab says the result looks fitted to the past (overfitting score high)." if overfit_reject and r.verdict == "promising"
                                                 else f"Latest Lab verdict is '{r.verdict}'. Only 'promising' can be paper traded."),
                    "recommendation": (r.summary or {}).get("recommendation"),
                    "overfitting": (r.summary or {}).get("overfitting")})
    out.sort(key=lambda x: (not x["eligible"], x["strategy"], x["instrument"]))
    return {"items": out}


class DeployIn(BaseModel):
    strategy: str
    instrument: str
    your_choice: bool = False  # switch on a strategy the Lab has not proven (paper, demo, signals)


@router.post("/api/trading/deployments", status_code=201)
def deploy(body: DeployIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    inst = body.instrument.upper().replace("/", "_")
    s = registry.get(db, body.strategy)
    if s is None or inst not in CATALOGUE:
        raise HTTPException(422, "Unknown strategy or pair.")
    if s.timeframe not in ("H1", "M15"):
        raise HTTPException(409, f"{s.name} can be tested in the Lab and seen on the chart, but live trading for its "
                                 "timeframe is not available.")
    from app.market_data.watch import chosen
    if inst not in chosen(db):
        raise HTTPException(422, f"{inst.replace('_', '/')} is switched off in your instrument list (Settings).")
    run = _latest_runs(db).get((body.strategy, inst))
    if run is not None and run.version != s.version:
        run = None  # a test of an older version says nothing about this one
    proven = run is not None and run.verdict == "promising" and \
        ((run.summary or {}).get("recommendation") or {}).get("action") != "reject"
    if not proven and not body.your_choice:
        why = ("Only strategies whose latest Lab test is 'promising' (same version) switch on by themselves."
               if run is None or run.verdict != "promising" else
               "The Lab rejected this result as likely fitted to the past (overfitting score high).")
        raise HTTPException(409, why + " You can still switch it on by your choice (not proven).")
    # your choice: Lab-chosen settings when there is a test, else the strategy's own defaults
    params = run.params if run is not None else dict(s.default_params)
    owner_choice = not proven
    dep = db.scalar(select(StrategyDeployment).where(StrategyDeployment.strategy == body.strategy,
                                                     StrategyDeployment.instrument == inst))
    if dep is None:
        dep = StrategyDeployment(strategy=body.strategy, instrument=inst, version=s.version, params=params,
                                 backtest_run_id=run.id if run else None, owner_choice=owner_choice, enabled=True,
                                 enabled_by=user.email)
        db.add(dep)
    else:
        dep.enabled, dep.version, dep.params, dep.backtest_run_id, dep.enabled_by = \
            True, s.version, params, (run.id if run else None), user.email
        dep.owner_choice = owner_choice
    db.commit()
    audit(db, user.email, "trading.deploy", strategy=body.strategy, instrument=inst, run_id=run.id if run else None,
          params=params, your_choice=owner_choice, lab_verdict=run.verdict if run else "not tested")
    return {"id": dep.id, "enabled": True, "your_choice": owner_choice,
            "note": None if proven else ("Switched on by your choice: the Lab has not proven this strategy. It trades on "
                                         "paper, demo and signals. Real money keeps its locks.")}


@router.get("/api/trading/choosable")
def choosable(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Every strategy the owner may switch on by choice, with its latest Lab verdict per pair (if any)."""
    from app.market_data.watch import chosen
    latest = _latest_runs(db)
    out = []
    for s in registry.all_for_lab(db):
        live_ok = s.timeframe in ("H1", "M15")
        out.append({"strategy": s.key, "name": s.name, "timeframe": s.timeframe, "description": s.description,
                    "live_ok": live_ok, "why_not_live": None if live_ok else "Live trading for this strategy is not switched on yet.",
                    "verdicts": {inst: r.verdict for (k, inst), r in latest.items() if k == s.key and r.version == s.version}})
    return {"strategies": out, "instruments": list(chosen(db))}


@router.post("/api/trading/deployments/{dep_id}/disable")
def undeploy(dep_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    dep = db.get(StrategyDeployment, dep_id)
    if not dep:
        raise HTTPException(404, "Not found")
    dep.enabled = False
    db.commit()
    audit(db, user.email, "trading.undeploy", strategy=dep.strategy, instrument=dep.instrument)
    return {"id": dep.id, "enabled": False}


# ---------------- positions ----------------

class CloseIn(BaseModel):
    confirm: bool = False


def _close_at_market(db: Session, positions: list[Position], user: User, reason: str) -> list[dict]:
    """Close the given trades one by one; stops with an error message at a failure (single-trade close)."""
    from app.trading.safety import close_position
    quotes, err = _quotes(db)
    now = datetime.now(timezone.utc)
    done = []
    for p in positions:
        try:
            close_position(db, p, reason, quotes, now)
        except LookupError as e:
            raise HTTPException(503, f"{e} {err or ''}".strip())
        except Exception as e:  # broker errors
            db.rollback()
            raise HTTPException(502, str(e))
        audit(db, user.email, "trading.position_closed", position_id=p.id, reason=reason, broker=p.broker,
              price=float(p.exit_price) if p.exit_price is not None else None)
        done.append(_pos(p))
    return done


@router.post("/api/trading/positions/{pos_id}/close")
def close_one(pos_id: int, body: CloseIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not body.confirm:
        raise HTTPException(400, "Confirmation required.")
    p = db.get(Position, pos_id)
    if not p or p.status != "open":
        raise HTTPException(404, "No open position with that id.")
    return {"closed": _close_at_market(db, [p], user, "manual close")}


class CloseAllIn(BaseModel):
    confirm_text: str


@router.post("/api/trading/positions/close-all")
def close_all(body: CloseAllIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if body.confirm_text.strip().upper() != "CLOSE ALL":
        raise HTTPException(400, "Type CLOSE ALL to confirm.")
    from app.trading.safety import liquidate_all
    res = liquidate_all(db, "manual close all", user.email)
    closed = [_pos(p) for p in db.scalars(select(Position).where(Position.id.in_(res["closed"]))).all()] if res["closed"] else []
    return {"closed": closed, "failed": res["failed"]}


@router.get("/api/trading/positions")
def positions(status: Literal["open", "closed"] = "closed", limit: int = 50, db: Session = Depends(get_db),
              _: User = Depends(get_current_user)):
    rows = db.scalars(select(Position).where(Position.status == status).order_by(Position.id.desc())
                      .limit(min(max(limit, 1), 500))).all()
    return {"items": [_pos(p) for p in rows]}


@router.get("/api/trading/decisions")
def decisions(limit: int = 50, outcome: Literal["approved", "rejected", "ai_rejected", "ai_wait", "no_edge"] | None = None, db: Session = Depends(get_db),
              _: User = Depends(get_current_user)):
    q = select(Decision).order_by(Decision.id.desc()).limit(min(max(limit, 1), 500))
    if outcome:
        q = q.where(Decision.outcome == outcome)
    return {"items": [_decision(x) for x in db.scalars(q).all()]}


# ---------------- analytics ----------------

@router.get("/api/trading/analytics")
def analytics(source: Literal["paper", "demo", "real", "signals", "backtest"] | None = None, db: Session = Depends(get_db),
              _: User = Depends(get_current_user)):
    """Results for ONE source at a time (backtest, paper, demo, real money or signals), never mixed.
    Without `source`, the source of the account in use now."""
    from app.trading import analytics as an
    names = registry.names(db)
    current = an.source_of(st.system_state(db).broker)
    source = source or current
    closed_all = db.scalars(select(Position).where(Position.status == "closed").order_by(Position.closed_at)).all()
    open_all = db.scalars(select(Position).where(Position.status == "open")).all()
    latest = _latest_runs(db)
    tabs = [{"key": "backtest", "title": an.TITLES["backtest"], "trades": sum(int(((r.summary or {}).get("out_of_sample") or {}).get("trades") or 0)
                                                                         for r in latest.values()), "open": 0}]
    for k in an.SOURCES:
        tabs.append({"key": k, "title": an.TITLES[k], "trades": sum(1 for p in closed_all if an.source_of(p.broker) == k),
                     "open": sum(1 for p in open_all if an.source_of(p.broker) == k)})
    out = {"source": source, "current_source": current, "sources": tabs, "label": an.LABELS[source],
           "compare": an.compare(closed_all, latest, names)}
    if source == "backtest":
        return out | {"backtest": an.backtest_rows(latest, names)}
    closed = [p for p in closed_all if an.source_of(p.broker) == source]
    brokers = {p.broker for p in closed} | ({st.system_state(db).broker} if current == source else set())
    snaps_all = db.scalars(select(EquitySnapshot).where(EquitySnapshot.broker.in_(brokers or {"-"})).order_by(EquitySnapshot.time)).all()
    pick = st.system_state(db).broker if current == source else (snaps_all[-1].broker if snaps_all else None)
    snaps = [x for x in snaps_all if x.broker == pick]
    rej = db.scalars(select(Decision).where(Decision.outcome == "rejected").order_by(Decision.id.desc()).limit(500)).all()
    blockers: dict = {}
    for x in rej:
        for c in x.checks:
            if not c["passed"]:
                blockers[c["name"]] = blockers.get(c["name"], 0) + 1
    return out | an.summary(closed, snaps, names) | {
        "equity_account": pick, "rejection_reasons": dict(sorted(blockers.items(), key=lambda kv: -kv[1]))}


# ---------------- controls ----------------

class ModeIn(BaseModel):
    mode: str


@router.post("/api/system/mode")
def set_mode(body: ModeIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if body.mode == "live":
        raise HTTPException(403, "Live trading is not available. It unlocks only in Phase 7, after broker integration and testing.")
    if body.mode not in ("analysis_only", "paper"):
        raise HTTPException(422, "Mode must be analysis_only or paper.")
    s = st.system_state(db)
    before = s.mode
    s.mode = body.mode
    s.new_trades_enabled = body.mode == "paper" and not s.emergency_stop
    db.commit()
    audit(db, user.email, "system.mode", before=before, after=body.mode)
    return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": s.emergency_stop,
            "approval_required": not ideas_mod.automatic(s)}


class SwitchIn(BaseModel):
    on: bool


@router.post("/api/system/emergency-stop")
def emergency(body: SwitchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """ON: no new orders and every open trade is closed (see app/trading/safety.py for the policy).
    OFF: nothing reopens, and new trades stay off until switched on again on purpose."""
    s = st.system_state(db)
    if body.on:
        from app.trading.safety import activate_emergency_stop
        res = activate_emergency_stop(db, user.email, "switched on by user")
        return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": True,
                "closed": res["closed"], "failed": res["failed"]}
    s.emergency_stop = False
    db.commit()
    audit(db, user.email, "system.emergency_stop", on=False)
    try:
        from app.notify.service import send
        send(db, "risk_alerts", f"estop:False:{datetime.now(timezone.utc):%Y%m%d%H%M%S}", "Emergency stop released",
             "New trades stay off until you switch them on.")
    except Exception:
        db.rollback()
    return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": False}


@router.post("/api/system/new-trades")
def new_trades(body: SwitchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    s = st.system_state(db)
    if body.on and s.emergency_stop:
        raise HTTPException(409, "Release the emergency stop first.")
    if body.on and s.mode == "analysis_only":
        raise HTTPException(409, "Switch to paper trading mode first.")
    from app.brokers.service import is_live
    if body.on and is_live(s.broker):
        from app.brokers.service import live_problem
        problem = live_problem(db)
        if problem:
            raise HTTPException(403, problem)
    s.new_trades_enabled = body.on
    db.commit()
    audit(db, user.email, "system.new_trades", on=body.on)
    return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": s.emergency_stop}


class BrokerIn(BaseModel):
    broker: str = Field(max_length=20)  # paper | signals | <oanda|capital|ctrader|metaapi>_<practice|live>
    account: int | None = None  # one of your connected broker accounts; empty = the server's OANDA (owner only, practice)


@router.post("/api/system/broker")
def set_broker(body: BrokerIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Switch between simulated fills and one of your broker accounts. Only with no open positions.
    A real-money account also needs the server switch on and real money unlocked by this user."""
    from app.brokers import service as brokers
    from app.db.models import BrokerAccount
    from app.execution.oanda_broker import BrokerError, OandaBroker
    if body.broker not in brokers.BROKER_NAMES:
        raise HTTPException(422, "Unknown broker.")
    s = st.system_state(db)
    simulated = body.broker in brokers.SIMULATED
    account_id = body.account if not simulated else None
    if s.broker == body.broker and (simulated or s.broker_account_id == account_id):
        return {"broker": s.broker, "account": s.broker_account_id}
    if db.scalar(select(Position.id).where(Position.status == "open").limit(1)):
        raise HTTPException(409, "Close all open positions before switching broker.")
    if brokers.is_live(body.broker):
        problem = brokers.live_problem(db)
        if problem:
            raise HTTPException(403, problem)
        if account_id is None:
            raise HTTPException(422, "Choose which real-money account to use.")
    if body.broker == "signals" and not float(st.risk_settings(db).signal_balance or 0) > 0:
        raise HTTPException(422, "Type your trading account's balance first, so each signal's size fits your account.")
    if not simulated:
        if account_id is not None:
            row = db.scalar(select(BrokerAccount).where(BrokerAccount.id == account_id))
            if row is None:
                raise HTTPException(404, "No such broker account.")
            want = "live" if brokers.is_live(body.broker) else "practice"
            if row.environment != want:
                raise HTTPException(409, "That account is a real-money account." if want == "practice" else "That account is a demo account.")
            if row.kind != brokers.kind_of(body.broker):
                raise HTTPException(409, "That account belongs to another broker.")
            try:
                b = brokers.broker_for_account(db, row)
            except BrokerError as e:
                raise HTTPException(409, str(e))
        else:
            if body.broker != "oanda_practice":
                raise HTTPException(422, "Choose which account to use.")
            if user.role != "owner":
                raise HTTPException(409, "Connect your broker demo account first (Settings, Broker accounts).")
            cfg = get_settings()
            if cfg.oanda_environment != "practice":
                raise HTTPException(403, "OANDA_ENVIRONMENT is 'live'. The server's own account is used for practice only.")
            try:
                b = OandaBroker(db, cfg.oanda_api_token, cfg.oanda_account_id, cfg.oanda_environment)
            except BrokerError as e:
                raise HTTPException(502, f"Cannot use OANDA practice: {e}")
        try:
            info = brokers.check_account(b)
        except brokers.BrokerSetupError as e:
            raise HTTPException(e.status, str(e))
        if info["foreign_trades"]:
            raise HTTPException(409, f"This account has {info['foreign_trades']} open trade(s) not made by this platform. Close them at {b.title} first.")
    before = s.broker
    s.broker, s.broker_account_id, s.reconcile_issues, s.broker_error = body.broker, account_id, [], None
    s.new_trades_enabled = False  # switch new trades on again on purpose after checking the new broker
    db.commit()
    audit(db, user.email, "system.broker", before=before, after=body.broker, account=account_id)
    return {"broker": s.broker, "account": account_id, "new_trades_enabled": False}


LIVE_PHRASE = "REAL MONEY"


class LiveUnlockIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    confirm_text: str = Field(max_length=40)


@router.post("/api/system/live-unlock")
def live_unlock(body: LiveUnlockIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The user's own opt-in to real money. Needs the server switch, their password and the typed phrase."""
    from app.core.security import verify_password
    if not get_settings().live_trading_enabled:
        raise HTTPException(403, "Real-money trading is not available on this platform yet.")
    if body.confirm_text.strip().upper() != LIVE_PHRASE:
        raise HTTPException(422, f"Type {LIVE_PHRASE} to confirm.")
    from datetime import timedelta
    from sqlalchemy import func
    from app.db.models import AuditLog
    tries = db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "system.live_unlock_failed", AuditLog.actor == user.email,
        AuditLog.created_at >= datetime.now(timezone.utc) - timedelta(minutes=15))) or 0
    if tries >= 5:
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    if not verify_password(body.password, user.password_hash):
        audit(db, user.email, "system.live_unlock_failed")
        raise HTTPException(403, "Wrong password.")
    s = st.system_state(db)
    s.live_unlocked_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, user.email, "system.live_unlocked")
    return {"live_unlocked": True}


class RealUnprovenIn(BaseModel):
    on: bool
    password: str = ""
    confirm_text: str = ""


UNPROVEN_PHRASE = "MY RISK"


@router.post("/api/system/real-unproven")
def real_unproven(body: RealUnprovenIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The user's own switch: let real money trade a Lab-passed strategy before its edge is statistically proven.
    Turning it ON needs the password and the typed phrase; OFF works at once. The AI and chat can't use it."""
    s = st.system_state(db)
    if not body.on:
        s.real_unproven_at = None
        db.commit()
        audit(db, user.email, "system.real_unproven", on=False)
        return {"real_unproven": False}
    from app.core.security import verify_password
    if body.confirm_text.strip().upper() != UNPROVEN_PHRASE:
        raise HTTPException(422, f"Type {UNPROVEN_PHRASE} to confirm.")
    from sqlalchemy import func
    from app.db.models import AuditLog
    tries = db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "system.real_unproven_failed", AuditLog.actor == user.email,
        AuditLog.created_at >= datetime.now(timezone.utc) - timedelta(minutes=15))) or 0
    if tries >= 5:
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    if not verify_password(body.password, user.password_hash):
        audit(db, user.email, "system.real_unproven_failed")
        raise HTTPException(403, "Wrong password.")
    s.real_unproven_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, user.email, "system.real_unproven", on=True)
    return {"real_unproven": True}


@router.post("/api/system/live-lock")
def live_lock(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Turns real money off for this user at once. New trades stop; open real trades are still managed
    (and can be closed); with none open, the user goes back to simulated trading."""
    s = st.system_state(db)
    s.live_unlocked_at = None
    s.real_unproven_at = None  # locking real money also ends the "before proof" choice
    from app.brokers.service import is_live
    if is_live(s.broker):
        s.new_trades_enabled = False
        if not db.scalar(select(Position.id).where(Position.status == "open").limit(1)):
            s.broker, s.broker_account_id = "paper", None
    db.commit()
    audit(db, user.email, "system.live_locked")
    return {"live_unlocked": False, "broker": s.broker}


# ---------------- risk settings ----------------

RISK_FIELDS = {  # name: (min, max, direction that is LOOSER)
    "risk_per_trade_pct": (0.05, 2.0, "up"), "max_daily_loss_pct": (0.2, 5.0, "up"),
    "max_weekly_loss_pct": (0.5, 10.0, "up"), "max_drawdown_pct": (2.0, 30.0, "up"),
    "max_open_positions": (1, 10, "up"), "max_positions_per_currency": (1, 5, "up"),
    "min_reward_risk": (0.5, 5.0, "down"), "min_stop_pips": (1.0, 100.0, "down"), "max_leverage": (1.0, 30.0, "up"),
    "max_total_risk_pct": (0.2, 10.0, "up"), "max_correlated_risk_pct": (0.1, 5.0, "up"),
    "max_slippage_stop_pct": (5.0, 100.0, "up"), "min_stop_atr": (0.0, 3.0, "down"),
    "max_losing_streak": (2, 10, "up"), "streak_pause_hours": (1, 168, "down"),
    "weekend_cutoff_hours": (0.0, 24.0, "down"), "min_demo_trades": (10, 200, "down"),
    # trade management: protects open profit; turning it on or off is not "loosening"
    "be_at_r": (0.0, 5.0, None), "trail_atr": (0.0, 5.0, None), "partial_at_r": (0.0, 5.0, None),
    "partial_pct": (10.0, 90.0, None),
}
INT_FIELDS = {"max_open_positions", "max_positions_per_currency", "max_losing_streak", "streak_pause_hours", "min_demo_trades"}
NEW_RISK_FIELDS = ("max_total_risk_pct", "max_correlated_risk_pct", "max_slippage_stop_pct", "min_stop_atr",
                   "max_losing_streak", "streak_pause_hours", "weekend_cutoff_hours", "min_demo_trades",
                   "be_at_r", "trail_atr", "partial_at_r", "partial_pct", "close_before_weekend")
SESSION_NAMES = [s[0] for s in SESSIONS]


class RiskIn(BaseModel):
    risk_per_trade_pct: float
    max_daily_loss_pct: float
    max_weekly_loss_pct: float
    max_drawdown_pct: float
    max_open_positions: int
    max_positions_per_currency: int
    min_reward_risk: float
    min_stop_pips: float
    max_leverage: float
    block_when_calendar_unknown: bool
    allowed_sessions: list[str] = Field(min_length=1)
    # Phase B limits; left out (older page) = keep the current value
    max_total_risk_pct: float | None = None
    max_correlated_risk_pct: float | None = None
    max_slippage_stop_pct: float | None = None
    min_stop_atr: float | None = None
    max_losing_streak: int | None = None
    streak_pause_hours: int | None = None
    weekend_cutoff_hours: float | None = None
    min_demo_trades: int | None = None
    be_at_r: float | None = None
    trail_atr: float | None = None
    partial_at_r: float | None = None
    partial_pct: float | None = None
    close_before_weekend: bool | None = None

    @field_validator("allowed_sessions")
    @classmethod
    def _sess(cls, v):
        bad = [x for x in v if x not in SESSION_NAMES]
        if bad:
            raise ValueError(f"Unknown sessions: {bad}")
        return list(dict.fromkeys(v))


def _risk_dict(rs) -> dict:
    d = {k: float(getattr(rs, k)) if k not in INT_FIELDS else int(getattr(rs, k)) for k in RISK_FIELDS}
    return d | {"block_when_calendar_unknown": rs.block_when_calendar_unknown, "allowed_sessions": list(rs.allowed_sessions or []),
                "disabled_strategies": list(rs.disabled_strategies or []),
                "close_before_weekend": bool(rs.close_before_weekend),
                "updated_at": rs.updated_at.isoformat() if rs.updated_at else None, "updated_by": rs.updated_by}


@router.get("/api/risk/settings")
def get_risk(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"settings": _risk_dict(st.risk_settings(db)), "bounds": {k: [a, b] for k, (a, b, _) in RISK_FIELDS.items()},
            "sessions": SESSION_NAMES}


@router.put("/api/risk/settings")
def put_risk(body: RiskIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    data = body.model_dump()
    rs = st.risk_settings(db)
    for k in NEW_RISK_FIELDS:
        if data[k] is None:
            v = getattr(rs, k)
            data[k] = bool(v) if k == "close_before_weekend" else int(v) if k in INT_FIELDS else float(v)
    for k, (lo, hi, _) in RISK_FIELDS.items():
        if not lo <= data[k] <= hi:
            raise HTTPException(422, f"{k} must be between {lo} and {hi}.")
    if data["max_daily_loss_pct"] > data["max_weekly_loss_pct"]:
        raise HTTPException(422, "Daily loss limit cannot be larger than the weekly limit.")
    if data["risk_per_trade_pct"] > data["max_daily_loss_pct"]:
        raise HTTPException(422, "Risk per trade cannot be larger than the daily loss limit.")
    if data["max_correlated_risk_pct"] < data["risk_per_trade_pct"]:
        raise HTTPException(422, "Correlated risk limit cannot be smaller than the risk per trade (no trade could pass).")
    if data["max_total_risk_pct"] < data["max_correlated_risk_pct"]:
        raise HTTPException(422, "Total open risk limit cannot be smaller than the correlated risk limit.")
    before = _risk_dict(rs)
    loosened = [k for k, (_, _, way) in RISK_FIELDS.items() if way
                if (way == "up" and data[k] > before[k]) or (way == "down" and data[k] < before[k])]
    if before["block_when_calendar_unknown"] and not data["block_when_calendar_unknown"]:
        loosened.append("block_when_calendar_unknown")
    if set(data["allowed_sessions"]) - set(before["allowed_sessions"]):
        loosened.append("allowed_sessions")
    for k, v in data.items():
        setattr(rs, k, v)
    rs.updated_by = user.email
    db.commit()
    changes = {k: [before[k], data[k]] for k in data if before.get(k) != data[k]}
    audit(db, user.email, "risk.settings_changed", changes=changes, loosened=loosened)
    return {"settings": _risk_dict(rs), "loosened": loosened}


class StrategySwitchIn(BaseModel):
    strategy: str = Field(min_length=1, max_length=40)
    enabled: bool


@router.put("/api/risk/strategy-switch")
def strategy_switch(body: StrategySwitchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Switch one strategy off (or back on) on every pair. Off = the risk engine rejects its new trades;
    open trades keep their stops and targets."""
    rs = st.risk_settings(db)
    off = [x for x in (rs.disabled_strategies or []) if x != body.strategy]
    if not body.enabled:
        off.append(body.strategy)
    rs.disabled_strategies = off
    rs.updated_by = user.email
    db.commit()
    audit(db, user.email, "risk.strategy_switch", strategy=body.strategy, enabled=body.enabled,
          loosened=["disabled_strategies"] if body.enabled else [])
    return {"disabled_strategies": off}


@router.get("/api/risk/usage")
def risk_usage(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """How much of each risk limit is used right now (for the risk meter)."""
    now = datetime.now(timezone.utc)
    quotes, _err = _quotes(db)
    summary = None
    from app.brokers.service import is_real
    if is_real(st.system_state(db).broker):
        from app.execution.oanda_broker import BrokerError
        from app.trading.cycle import make_broker
        try:
            summary = make_broker(db).summary()
        except BrokerError:
            summary = None
    acct, info = st.account_state(db, quotes, now, summary)
    lim = st.limits(st.risk_settings(db))

    def meter(name, used, limit, unit):
        return {"name": name, "used": round(used, 2), "limit": round(limit, 2), "unit": unit,
                "pct": round(min(100.0, used / limit * 100), 1) if limit else 0.0}

    day_loss = max(0.0, -acct.day_pnl) / acct.day_start_equity * 100 if acct.day_start_equity else 0
    week_loss = max(0.0, -acct.week_pnl) / acct.week_start_equity * 100 if acct.week_start_equity else 0
    dd = (1 - acct.equity / acct.peak_equity) * 100 if acct.peak_equity else 0
    ccy: dict = {}
    for inst, *_ in acct.open_positions:
        for c in inst.split("_"):
            ccy[c] = ccy.get(c, 0) + 1
    return {"meters": [meter("Daily loss", day_loss, lim.max_daily_loss_pct, "%"),
                       meter("Weekly loss", week_loss, lim.max_weekly_loss_pct, "%"),
                       meter("Drawdown", max(0.0, dd), lim.max_drawdown_pct, "%"),
                       meter("Open positions", len(acct.open_positions), lim.max_open_positions, ""),
                       meter("Open risk to stops", acct.open_risk_usd / acct.equity * 100 if acct.equity else 0,
                             lim.max_total_risk_pct, "%")],
            "currency_exposure": [{"currency": c, "positions": n, "limit": lim.max_positions_per_currency}
                                  for c, n in sorted(ccy.items(), key=lambda kv: -kv[1])],
            "risk_per_trade_pct": lim.risk_per_trade_pct, "account": info}


# ---------------- signals only ----------------
# In "signals" mode nothing is sent to a broker. Each trade the bot approves becomes a signal the user places by hand.

SIGNAL_VALID_MINUTES = 60   # after this the entry price is old: skip it rather than chase it
SIGNAL_MAX_DRIFT = 0.25     # don't enter once price has moved a quarter of the stop distance past the entry


class SignalBalanceIn(BaseModel):
    balance: float = Field(gt=0, le=10_000_000)


@router.put("/api/signals/balance")
def set_signal_balance(body: SignalBalanceIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The balance of the account the user trades by hand. Signal sizes and loss limits use it."""
    rs = st.risk_settings(db)
    before = None if rs.signal_balance is None else float(rs.signal_balance)
    rs.signal_balance = round(body.balance, 2)
    db.commit()
    audit(db, user.email, "signals.balance", before=before, after=float(rs.signal_balance))
    return {"balance": float(rs.signal_balance)}


def _signal(p: Position, quotes: dict, now: datetime) -> dict:
    d = _pos(p, quotes)
    entry, stop0 = float(p.entry_price), float(p.initial_stop if p.initial_stop is not None else p.stop)
    gap = abs(entry - stop0) * SIGNAL_MAX_DRIFT
    ins = CATALOGUE.get(p.instrument)
    digits = ins.digits if ins else 5
    valid_until = p.opened_at + timedelta(minutes=SIGNAL_VALID_MINUTES)
    q = quotes.get(p.instrument) or {}
    now_px = q.get("ask") if p.direction == 1 else q.get("bid")
    beyond = round(entry + gap, digits) if p.direction == 1 else round(entry - gap, digits)
    if p.status != "open":
        state = "closed"
    elif now > valid_until:
        state = "running"  # too late to enter; still followed to its stop or target
    elif now_px is not None and ((p.direction == 1 and now_px > beyond) or (p.direction == -1 and now_px < beyond)):
        state = "moved"  # price ran away from the entry: skip it
    else:
        state = "fresh"
    return d | {"side": "Buy" if p.direction == 1 else "Sell", "pair": p.instrument.replace("_", "/"),
                "lots": lots(p.instrument, p.units), "valid_until": valid_until.isoformat(),
                "dont_enter_beyond": beyond, "price_now": now_px, "state": state,
                "stop_moved": p.initial_stop is not None and float(p.initial_stop) != float(p.stop),
                "action": p.signal_action}


@router.get("/api/signals")
def signals(limit: int = 30, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rs = st.risk_settings(db)
    rows = db.scalars(select(Position).where(Position.broker == "signals").order_by(Position.id.desc())
                      .limit(min(max(limit, 1), 200))).all()
    quotes = _quotes(db)[0] if any(p.status == "open" for p in rows) else {}
    now = datetime.now(timezone.utc)
    return {"on": st.system_state(db).broker == "signals",
            "balance": None if rs.signal_balance is None else float(rs.signal_balance),
            "valid_minutes": SIGNAL_VALID_MINUTES, "items": [_signal(p, quotes, now) for p in rows]}


class SignalActionIn(BaseModel):
    action: Literal["took", "skipped", "clear"]


@router.post("/api/signals/{pos_id}/action")
def signal_action(pos_id: int, body: SignalActionIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The user's own note on a signal: they placed it, or skipped it. Only for their records."""
    p = db.get(Position, pos_id)
    if not p or p.broker != "signals":
        raise HTTPException(404, "No signal with that id.")
    p.signal_action = None if body.action == "clear" else body.action
    db.commit()
    audit(db, user.email, "signals.action", position_id=p.id, choice=p.signal_action)
    return {"id": p.id, "action": p.signal_action}


# ---------------- ask me first: trade ideas to approve or reject ----------------

def _idea_or_404(db: Session, idea_id: int):
    from app.db.models import TradeIdea
    i = db.get(TradeIdea, idea_id)
    if i is None:
        raise HTTPException(404, "No trade idea with that id.")
    return i


@router.get("/api/trade-ideas")
def trade_ideas(limit: int = 10, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.db.models import TradeIdea
    from app.trading import ideas
    now = datetime.now(timezone.utc)
    ideas.expire_old(db, now)
    rows = db.scalars(select(TradeIdea).order_by(TradeIdea.id.desc()).limit(min(max(limit, 1), 50))).all()
    quotes = _quotes(db)[0] if any(r.status == "pending" for r in rows) else {}
    s = st.system_state(db)
    return {"asking": ideas.asking(db, now),
            "approval_required": not ideas.automatic(s), "automatic": ideas.automatic(s),
            "automatic_locked": not get_settings().auto_trading_allowed,
            "trading_on": ideas.trading_on(s, now), "asking_until": None,
            "items": [ideas.as_dict(r, quotes) for r in rows]}


@router.post("/api/trade-ideas/find")
def find_trade_ideas(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trading import ideas
    return ideas.find_now(db, datetime.now(timezone.utc), user.email)


@router.post("/api/trade-ideas/stop")
def stop_asking(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trading import ideas
    ideas.stop_window(db, user.email)
    return {"asking": False}


AUTO_CONFIRM = "I want automatic trades"


class AutomaticIn(BaseModel):
    on: bool
    confirm: str = ""


@router.post("/api/trading/automatic")
def automatic_trading(body: AutomaticIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The owner's own switch. Off (the default): every trade, paper included, waits for Approve, 24/7.
    On needs the exact confirmation sentence, typed by the owner. No timer, strategy, scheduler or AI command calls this."""
    from app.trading import ideas
    if body.on and not get_settings().auto_trading_allowed:
        raise HTTPException(409, "Trades can't go out without your tap right now: each trade waits for your own Approve.")
    if body.on and body.confirm.strip() != AUTO_CONFIRM:
        raise HTTPException(422, f'To let trades go out without your tap, type exactly: "{AUTO_CONFIRM}".')
    ideas.set_automatic(db, body.on, user.email, datetime.now(timezone.utc))
    return {"automatic": body.on, "approval_required": not body.on}


class IdeaApproveIn(BaseModel):
    confirm_real: bool = False


@router.post("/api/trade-ideas/{idea_id}/approve")
def approve_idea(idea_id: int, body: IdeaApproveIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Only a person's tap reaches this: the chat AI has no tool for it."""
    from app.trading import ideas
    idea = _idea_or_404(db, idea_id)
    try:
        pos = ideas.approve(db, idea, datetime.now(timezone.utc), user.email, body.confirm_real)
    except ideas.IdeaError as e:
        raise HTTPException(e.status, str(e))
    from app.trading import limits
    if not isinstance(pos, Position):  # a limit order (SLP): it waits at the broker for its price
        return {"idea": ideas.as_dict(idea), "position": None, "limit_order": limits.as_dict(pos)}
    return {"idea": ideas.as_dict(idea), "position": _pos(pos)}


@router.get("/api/limit-orders")
def list_limit_orders(limit: int = 30, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.db.models import PendingOrder
    from app.trading import limits
    rows = db.scalars(select(PendingOrder).order_by(PendingOrder.id.desc()).limit(min(max(limit, 1), 100))).all()
    return {"items": [limits.as_dict(r) for r in rows]}


@router.post("/api/limit-orders/{oid}/cancel")
def cancel_limit_order(oid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.db.models import PendingOrder
    from app.execution.broker import PaperBroker, SignalBroker
    from app.trading import limits
    po = db.get(PendingOrder, oid)
    if po is None:
        raise HTTPException(404, "Order not found.")
    if po.status not in limits.OPEN:
        raise HTTPException(409, f"This order is already {po.status}.")
    now = datetime.now(timezone.utc)
    from app.execution.oanda_broker import BrokerError
    if po.broker == "paper":
        b = PaperBroker(db)
    elif po.broker == "signals":
        b = SignalBroker(db)
    else:
        from app.brokers.service import current_broker
        try:
            b = current_broker(db)
        except BrokerError as e:
            raise HTTPException(502, f"Your trading account can't be reached: {e}")
        if b.name != po.broker:
            raise HTTPException(409, "This order is on a broker account that isn't selected now. Select it, or cancel it at the broker.")
    try:
        status = limits.end(db, b, po, "You cancelled it.", now)
    finally:
        if hasattr(b, "close_session"):
            b.close_session()
    audit(db, user.email, "trading.limit_cancelled", order_id=po.id)
    if status != "cancelled":
        raise HTTPException(502 if status in limits.OPEN else 409,
                            po.end_reason or f"The order is {status}." if status != "filled" else "It filled just before the cancel.")
    return limits.as_dict(po)


@router.post("/api/trade-ideas/{idea_id}/reject")
def reject_idea(idea_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trading import ideas
    idea = _idea_or_404(db, idea_id)
    try:
        ideas.reject(db, idea, datetime.now(timezone.utc), user.email)
    except ideas.IdeaError as e:
        raise HTTPException(e.status, str(e))
    return {"idea": ideas.as_dict(idea)}


# ---------------- stop-loss suggestions (AI suggests, the user approves, plain code decides) ----------------

def _suggestion_or_404(db: Session, sid: int):
    from app.db.models import StopSuggestion
    s = db.get(StopSuggestion, sid)
    if s is None:
        raise HTTPException(404, "Suggestion not found.")
    return s


@router.get("/api/stop-suggestions")
def stop_suggestions(limit: int = 10, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from app.db.models import StopSuggestion
    from app.trading import stops
    stops.expire_old(db, datetime.now(timezone.utc))
    rows = db.scalars(select(StopSuggestion).order_by(StopSuggestion.id.desc()).limit(min(max(limit, 1), 50))).all()
    return {"items": [stops.as_dict(s, db.get(Position, s.position_id)) for s in rows]}


@router.post("/api/stop-suggestions/{sid}/approve")
def approve_stop(sid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Only a person's tap reaches this: the chat AI has no tool for it."""
    from app.trading import stops
    s = _suggestion_or_404(db, sid)
    try:
        pos = stops.approve(db, s, _quotes(db)[0], datetime.now(timezone.utc), user.email)
    except stops.StopError as e:
        raise HTTPException(e.status, str(e))
    return {"suggestion": stops.as_dict(s, pos), "position": _pos(pos)}


@router.post("/api/stop-suggestions/{sid}/reject")
def reject_stop(sid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trading import stops
    s = _suggestion_or_404(db, sid)
    try:
        stops.reject(db, s, datetime.now(timezone.utc), user.email)
    except stops.StopError as e:
        raise HTTPException(e.status, str(e))
    return {"suggestion": stops.as_dict(s, db.get(Position, s.position_id))}
