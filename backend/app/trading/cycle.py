"""One paper-trading cycle. Safe to run as often as you like and safe after a restart:
all state lives in the database, each hourly bar is processed once per strategy (last_bar_time),
and each order has a unique client_order_id.

1. Manage open positions: check stop/target on 5-minute candles since the last check and on the live price.
2. For every enabled strategy deployment, on each newly closed 1-hour bar: signal -> risk engine -> paper broker.
3. Record every decision, take an equity snapshot, write a heartbeat.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.indicators import bars_to_frame
from app.calendar import service as calendar
from app.core.config import get_settings
from app.db.models import Decision, EquitySnapshot, Position, StrategyDeployment
from app.execution.broker import PaperBroker, SignalBroker
from app.execution.oanda_broker import BrokerError, BrokerRejected, BrokerUncertain, RealBroker
from app.market_data import service as market
from app.market_data.base import ProviderError
from app.market_data.instruments import pip_size
from app.market_data.sessions import session_status
from app.risk.engine import MarketState, Proposal, Quote, evaluate
from app.strategies import registry
from app.execution.lock import ExecutionBusy, execution_lock
from app.trading import memory as trade_memory
from app.trading import plan as plan_mod
from app.trading import state as st

log = logging.getLogger("trading")
M5 = timedelta(minutes=5)


def _quotes(db: Session | None = None) -> tuple[dict, str | None]:
    """Live prices for the signed-in user (with db: plus their own broker's prices for what only it offers)."""
    try:
        return {p["instrument"]: p for p in market.get_prices_for(db)["prices"]}, None
    except ProviderError as e:
        return {}, str(e)


def make_broker(db: Session):
    """The broker chosen in system_state: simulated, or the user's broker account (demo or real money)."""
    from app.brokers.service import current_broker, is_real
    s = get_settings()
    name = st.system_state(db).broker
    if is_real(name):
        return current_broker(db)
    if name == "signals":
        return SignalBroker(db)
    return PaperBroker(db, s.paper_slippage_pips)


def _live_stop(db: Session, why: str) -> None:
    """Real money and something looks wrong: emergency stop ON (not just new trades off), and an alert."""
    sysrow = st.system_state(db)
    if sysrow.emergency_stop:
        return
    sysrow.emergency_stop, sysrow.new_trades_enabled = True, False
    db.commit()
    from app.core.audit import audit
    audit(db, "system", "system.emergency_stop", on=True, reason=f"real money: {why}"[:200])
    try:
        from app.notify.service import send
        send(db, "risk_alerts", f"live-stop:{datetime.now(timezone.utc):%Y%m%d%H%M}", "Emergency stop ON (real money)",
             f"{why}. No new trades will open, and open trades are being closed. Check your broker account.")
    except Exception:
        db.rollback()


def broker_check(db: Session, broker, now: datetime) -> tuple[object, bool, str, list[str]]:
    """For a real broker: read the account and reconcile. Any failure -> broker not OK -> no new trades."""
    if not isinstance(broker, RealBroker):
        return None, True, "", []
    from app.execution.reconcile import reconcile
    sysrow = st.system_state(db)
    try:
        summary = broker.summary()
        if summary.currency != "USD":
            raise BrokerError(f"Account currency is {summary.currency}; this platform needs a USD account.")
        from app.trading import limits
        fill_notes = limits.sync_fills(db, broker, now)  # filled limit orders first, so reconciliation knows them
        rec = reconcile(db, broker)
    except BrokerError as e:
        sysrow.broker_error = str(e)
        db.commit()
        if broker.live:
            _live_stop(db, f"{broker.title} problem: {e}")
        return None, False, f"{broker.title} problem: {e}", [f"Broker: {e}"]
    sysrow.broker_ok_at, sysrow.broker_error = now, None
    db.commit()
    notes = fill_notes + [f"Reconciliation: {i}" for i in rec["issues"]]
    if rec["adopted"]:
        notes.append(f"Reconciliation adopted {rec['adopted']} trade(s) confirmed at {broker.title}.")
    if rec["closed"]:
        notes.append(f"{rec['closed']} trade(s) closed at {broker.title} were recorded.")
    if broker.live:
        from app.brokers.service import live_problem
        if rec["issues"]:
            _live_stop(db, "Broker and platform records do not match")
        problem = live_problem(db)
        if problem:  # open real trades are still managed; only new ones are blocked
            return summary, False, problem, notes + [f"No new real-money trades: {problem}"]
        return summary, True, f"{broker.title} real-money account connected and reconciled.", notes
    return summary, True, f"{broker.title} demo connected and reconciled.", notes


def manage_broker_positions(db: Session, broker, now: datetime) -> list[str]:
    """The broker holds stops and targets itself; here we only apply time exits."""
    notes = []
    if not isinstance(broker, RealBroker):
        return notes
    for pos in db.scalars(select(Position).where(Position.status == "open", Position.broker == broker.name)).all():
        if pos.max_hours and now - pos.opened_at >= timedelta(hours=pos.max_hours):
            try:
                broker.close(pos, None, "time", now)
            except BrokerError as e:
                notes.append(f"Time exit for {pos.instrument} failed: {e}")
    return notes


def manage_positions(db: Session, broker: PaperBroker, quotes: dict, now: datetime) -> list[str]:
    """Simulated positions (paper, and signals followed at live prices): stop, target and time exit."""
    notes = []
    for pos in db.scalars(select(Position).where(Position.status == "open", Position.broker == broker.name)).all():
        q = quotes.get(pos.instrument)
        if not q or q.get("stale"):
            notes.append(f"{pos.instrument}: no fresh price, position held without checks this cycle.")
            continue
        d, pip = pos.direction, pip_size(pos.instrument)
        half = (q["ask"] - q["bid"]) / 2
        slip = broker.slippage_pips * pip
        stop, target, entry = float(pos.stop), (None if pos.target is None else float(pos.target)), float(pos.entry_price)
        closed = False
        try:
            bars = market.get_adapter().get_candles(pos.instrument, "M5", 100)
        except ProviderError:
            bars = []
        # Only full 5-minute bars that started after the position opened (no pre-entry prices).
        for b in [b for b in bars if b.complete and b.time >= pos.checked_until]:
            lo, hi, op = b.low - d * half, b.high - d * half, b.open - d * half  # prices we could exit at
            fav, adv = ((hi - entry) if d == 1 else (entry - lo)) / pip, ((entry - lo) if d == 1 else (hi - entry)) / pip
            pos.mfe_pips, pos.mae_pips = max(float(pos.mfe_pips), round(fav, 1)), max(float(pos.mae_pips), round(adv, 1))
            gap_stop = op <= stop if d == 1 else op >= stop
            hit_stop = lo <= stop if d == 1 else hi >= stop
            hit_tgt = target is not None and (hi >= target if d == 1 else lo <= target)
            pos.checked_until = b.time + M5
            if gap_stop:
                broker.close(pos, op - d * slip, "stop (gap)", b.time + M5)
            elif hit_stop:  # stop first if a bar touched both
                broker.close(pos, stop - d * slip, "stop", b.time + M5)
            elif hit_tgt:
                broker.close(pos, target, "target", b.time + M5)
            else:
                continue
            closed = True
            break
        if closed:
            continue
        px = q["bid"] if d == 1 else q["ask"]  # live exit price
        if (d == 1 and px <= stop) or (d == -1 and px >= stop):
            broker.close(pos, px - d * slip, "stop", now)
        elif target is not None and ((d == 1 and px >= target) or (d == -1 and px <= target)):
            broker.close(pos, target, "target", now)
        elif pos.max_hours and now - pos.opened_at >= timedelta(hours=pos.max_hours):
            broker.close(pos, px - d * slip, "time", now)
        else:
            db.commit()
    return notes


def manage_trades(db: Session, broker, quotes: dict, now: datetime, broker_name: str) -> list[str]:
    """After-entry management for open trades: weekend close, break-even, trailing stop, partial profit.
    Stops only ever move to LESS risk. Any broker error leaves the trade exactly as it was (its stop still holds)."""
    from app.analysis.indicators import atr as _atr
    from app.trading.manage import plan
    notes = []
    rs = st.risk_settings(db)
    cfg = st.management(rs)
    weekend = rs.close_before_weekend and 0 < st.hours_to_weekend(now) <= 0.5
    if not cfg.on and not weekend:
        return notes
    for pos in db.scalars(select(Position).where(Position.status == "open", Position.broker == broker_name)).all():
        q = quotes.get(pos.instrument)
        if not q or q.get("stale"):
            continue
        d = pos.direction
        px = q["bid"] if d == 1 else q["ask"]
        try:
            if weekend:
                broker.close(pos, px, "weekend", now)
                notes.append(f"{pos.instrument}: closed before the weekend.")
                continue
            if pos.initial_stop is None:  # first look: remember the original stop and size
                pos.initial_stop, pos.initial_units = pos.stop, pos.units
                db.commit()
            pip = pip_size(pos.instrument)
            entry = float(pos.entry_price)
            fav = (px - entry) * d / pip
            if fav > float(pos.mfe_pips or 0):
                pos.mfe_pips = round(fav, 1)
            best = entry + d * float(pos.mfe_pips or 0) * pip
            atr = None
            if cfg.trail_atr:
                try:
                    df = bars_to_frame(market.get_candles(db, pos.instrument, "H1", 60)["candles"])
                    df = df[df["complete"]]
                    a = float(_atr(df, 14).iloc[-1]) if len(df) > 20 else None
                    atr = a if a and a == a else None
                except (ProviderError, KeyError, ValueError):
                    atr = None
            act = plan(d, entry, float(pos.initial_stop), float(pos.stop), px, best, atr, cfg, pos.partial_taken,
                       min_gap=2 * pip)
            if act.partial_fraction:
                units = int(int(pos.units) * act.partial_fraction)
                got = broker.close_part(pos, units, px, now) if units > 0 else 0.0
                pos.partial_taken = True  # once only, even if the part was too small to send
                db.commit()
                if units > 0:
                    notes.append(f"{pos.instrument}: took {units} units off ({got:+.2f} USD).")
            if act.new_stop is not None:
                broker.move_stop(pos, act.new_stop)
            if act.notes:
                pos.manage_note = ((pos.manage_note + " ") if pos.manage_note else "") + " ".join(act.notes)
                pos.manage_note = pos.manage_note[-1000:]
                db.commit()
        except (BrokerError, NotImplementedError) as e:
            db.rollback()
            notes.append(f"{pos.instrument}: trade management skipped ({e}); its stop is unchanged.")
    return notes


def _tested(db, dep) -> dict | None:
    """The Lab results (unseen-data part) of the test that allowed this strategy on this pair."""
    from app.db.models import BacktestRun
    from app.trading.odds import tested_odds
    return tested_odds(db.get(BacktestRun, dep.backtest_run_id)) if dep.backtest_run_id else None


def _record(db, dep, bar_time, sig, outcome, reason, proposal, checks, position_id=None, ai_decision=None, ai_record=None):
    db.add(Decision(strategy=dep.strategy, instrument=dep.instrument, bar_time=bar_time, direction=sig.direction,
                    outcome=outcome, reason=reason, proposal=proposal, checks=checks, position_id=position_id,
                    ai_decision=ai_decision, ai_record=ai_record))
    db.commit()


def _ai_review(db, dep, sig, proposal, result, quotes, now, ev) -> tuple[str, dict]:
    """Ask the AI agent about a trade the risk engine already approved. It can only veto or delay."""
    from app.ai import decision_agent, llm
    from app.analysis import conditions
    from app.analysis.service import analyse_instrument
    from app.db.models import BacktestRun
    if not llm.configured():
        return "ERROR", {"error": "AI not connected (GEMINI_API_KEY missing)."}
    try:
        analysis = analyse_instrument(db, dep.instrument)
        analysis["conditions"] = conditions.evaluate(dep.instrument, quotes.get(dep.instrument), analysis, ev, now)
    except ProviderError:
        analysis = None
    run = db.get(BacktestRun, dep.backtest_run_id) if dep.backtest_run_id else None
    lab = None
    if run:
        oos, wf = run.summary.get("out_of_sample", {}), run.summary.get("walk_forward", {})
        lab = {"verdict": run.verdict, "unseen_trades": oos.get("trades"), "unseen_expectancy_r": oos.get("expectancy_r"),
               "unseen_profit_factor": oos.get("profit_factor"), "walk_forward_expectancy_r": wf.get("expectancy_r"),
               "label": "historical simulation"}
    _, info = st.account_state(db, quotes, now)
    opens = [{"instrument": p.instrument, "direction": "buy" if p.direction == 1 else "sell", "strategy": p.strategy}
             for p in db.scalars(select(Position).where(Position.status == "open")).all()]
    ctx = decision_agent.build_context(
        {"strategy": dep.strategy, "instrument": dep.instrument, "direction": "buy" if sig.direction == 1 else "sell",
         "reason": sig.reason, "entry_ref": proposal["entry_ref"], "stop": sig.stop, "target": sig.target},
        analysis, {"approved": True, "units": result.units, "risk_usd": result.risk_usd}, info, ev, lab, opens)
    return decision_agent.review(db, ctx)


def _explain(db, dep, strat, sig, proposal, result, acct_state, ev, broker, now) -> None:
    """Plain explanation of the trade, written BEFORE the order is sent and saved with the decision.
    Text only: it is never read by the risk engine or the broker, so it can't change or unlock anything."""
    from app.intel.conditions import classify
    from app.intel.explain import explain_trade
    from app.intel.plain import source_of_broker
    analysis = market_state = None
    try:
        from app.analysis.service import analyse_instrument
        analysis = analyse_instrument(db, dep.instrument)
        market_state = classify(dep.instrument, analysis)
        proposal["market"] = {k: market_state.get(k) for k in ("primary", "labels", "headline")}
    except Exception:  # noqa: BLE001 - an explanation problem must never block or change a trade
        db.rollback()
        log.exception("market condition for explanation failed")
    try:
        events = calendar.upcoming(db, now, days=2)
        proposal["explain"] = explain_trade(
            strategy=dep.strategy, strategy_name=getattr(strat, "name", dep.strategy), instrument=dep.instrument,
            direction=sig.direction, price=result.entry, stop=sig.stop, target=sig.target, units=result.units,
            risk_usd=result.risk_usd, equity=acct_state.equity, signal_reason=sig.reason,
            source=source_of_broker(broker.name if isinstance(broker, RealBroker) else "paper"),
            market=market_state, analysis=analysis, events=events, tested=proposal.get("tested"),
            news_known=ev.get("known", False))
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("trade explanation failed")


def _plan(dep, strat, sig, proposal: dict, result, ev: dict, real: bool) -> dict | None:
    """The structured trade plan (entry zone, stop, target, size, evidence, honest confidence, verdict)."""
    try:
        return plan_mod.build(instrument=dep.instrument, direction=sig.direction, entry=result.entry, stop=sig.stop,
                              target=sig.target, units=result.units, risk_usd=result.risk_usd, strategy=dep.strategy,
                              strategy_name=getattr(strat, "name", dep.strategy), reason=sig.reason,
                              tested=proposal.get("tested"), market=proposal.get("market"), explain=proposal.get("explain"),
                              event_risk=ev, real_money=real)
    except Exception:  # noqa: BLE001 - a missing plan blocks real money (checked by the caller), never practice
        log.exception("trade plan failed")
        return None


def _exec_lock(db: Session):
    """One order at a time for the current user's active trading account."""
    from app.core.tenant import current_user_id
    sysrow = st.system_state(db)
    return execution_lock(db, current_user_id(db), sysrow.broker, sysrow.broker_account_id)


def save_memory(db: Session, pos, proposal: dict | None, quote: dict | None, now: datetime, how: str) -> None:
    """Trade memory, saved once at open. A memory problem never affects the trade."""
    try:
        pos.memory = trade_memory.at_open(pos, proposal, quote, now, how)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("trade memory failed")


def with_pending(db: Session, acct_state, exclude_order: int | None = None):
    """Limit orders waiting to fill count like open trades in every risk check (one per pair, exposure, total and
    correlated risk, loss room), because they can turn into trades at any moment."""
    from dataclasses import replace as _replace
    from app.db.models import PendingOrder
    from app.risk.engine import notional_usd
    rows = db.scalars(select(PendingOrder).where(PendingOrder.status.in_(("waiting", "placed")))).all()
    extra = []
    for po in rows:
        if po.id == exclude_order:
            continue
        try:
            n = notional_usd(po.instrument, float(po.units), float(po.entry))
        except Exception:  # no USD rate right now: still counts for one-per-pair, exposure and risk
            n = 0.0
        extra.append((po.instrument, int(po.direction), n, float(po.risk_usd)))
    if not extra:
        return acct_state
    return _replace(acct_state, open_positions=tuple(acct_state.open_positions) + tuple(extra),
                    open_risk_usd=acct_state.open_risk_usd + sum(x[3] for x in extra))


def risk_check(db: Session, broker, instrument: str, strategy: str, direction: int, stop: float, target, last_close: float,
               atr: float | None, quotes: dict, now: datetime, summary=None, broker_ok: bool = True, broker_note: str = "",
               asking: bool = False, tested: dict | None = None, limit_entry: float | None = None,
               exclude_order: int | None = None):
    """Every risk check for one proposed trade. Returns (result, event_risk, account_state, quote_dict).
    asking: "Ask me first" is on, so the trade only goes out when the user taps Approve; the trading and new-trades
    switches count as on for it. The emergency stop, loss limits, broker health and real-money rules all still apply."""
    from dataclasses import replace as _replace
    from app.market_data.specs import spec_for
    lim = st.limits(st.risk_settings(db))
    sess = session_status(now)
    q = quotes.get(instrument)
    quote = Quote(q["bid"], q["ask"], q["stale"], q["tradeable"], q.get("quote_usd")) if q else None
    acct_state, _ = st.account_state(db, quotes, now, summary)
    acct_state = with_pending(db, acct_state, exclude_order)
    ev = calendar.event_risk(db, instrument.split("_"), now)
    mkt = MarketState(sess["market_open"], frozenset(x["name"] for x in sess["sessions"] if x["active"]),
                      ev["known"], tuple(f"{e['currency']} {e['title']}" for e in ev["blocking"]),
                      st.hours_to_weekend(now))
    prop = Proposal(instrument, direction, stop, target, strategy, last_close, atr, limit_entry)
    ctl = st.controls(st.system_state(db), broker_ok, broker_note)
    if asking:
        ctl = _replace(ctl, mode="paper", new_trades_enabled=True)
    if getattr(broker, "live", False):  # real money: needs a good demo record for this strategy on this pair
        ok_demo, demo_note = st.demo_record(db, strategy, instrument, int(st.risk_settings(db).min_demo_trades),
                                            (tested or {}).get("expectancy_r"))
        ctl = _replace(ctl, real_money=True, demo_ok=ok_demo, demo_note=demo_note)
    return evaluate(prop, quote, acct_state, lim, ctl, mkt, spec_for(db, instrument)), ev, acct_state, q


def _watch_record(db, strat, dep, df, arrays, now):
    """Keep this strategy's watchlist row current with what it saw on this candle (explanation only)."""
    from app.trading import watch
    try:
        res = strat.assess(len(df) - 1, arrays, dep.params)
        watch.record(db, strat, dep.params, dep.instrument, df, now, assessed=res)
        db.commit()
        return res
    except Exception:
        db.rollback()
        log.exception("watchlist record failed for %s %s", dep.strategy, dep.instrument)
        return None


def _watch_note(db, strat, instrument, now, note):
    from app.trading import watch
    try:
        watch.no_data(db, strat, instrument, now, note)
        db.commit()
    except Exception:
        db.rollback()


def process_deployments(db: Session, broker, quotes: dict, now: datetime, summary=None,
                        broker_ok: bool = True, broker_note: str = "", on_demand: bool = False,
                        report: list | None = None) -> list[str]:
    """Look for trades on every switched-on strategy. While "Ask me first" is on, an approved trade becomes an idea
    for the user to Approve or Reject (nothing is sent). on_demand: the user just asked ("I want to trade today"):
    look at the latest finished hour even if it was already checked, and say per strategy what came of it."""
    from app.trading import ideas as ideas_mod
    notes = []
    report = report if report is not None else []
    system = st.system_state(db)
    asking = ideas_mod.asking(db, now)
    if system.mode != "paper" and not asking:
        return notes
    # Manual approval, 24/7 (paper included): unless the owner switched automatic trading on, every trade found
    # becomes an idea for Approve/Reject. No timer, strategy or scheduler changes this.
    needs_tap = asking or not ideas_mod.automatic(system)
    for dep in db.scalars(select(StrategyDeployment).where(StrategyDeployment.enabled.is_(True))).all():
        pair = dep.instrument.replace("_", "/")
        strat = registry.get(db, dep.strategy)
        if strat is None or strat.version != dep.version:
            notes.append(f"{dep.strategy} {dep.instrument}: strategy version changed; re-validate before trading.")
            report.append({"pair": pair, "strategy": dep.strategy, "result": "Its strategy changed, so it needs a new Lab test."})
            continue
        try:
            res = market.get_candles(db, dep.instrument, strat.timeframe, min(max(300, strat.warmup + 100), 5000),
                                     store_last=50)
        except ProviderError as e:
            notes.append(f"{dep.instrument}: {e}")
            report.append({"pair": pair, "strategy": dep.strategy, "result": f"No prices right now: {e}"})
            continue
        if not res["live"]:
            notes.append(f"{dep.instrument}: candles not live; no new signals.")
            msg = "Market data is not live (only stored candles), so trading is off for it until live prices return."
            report.append({"pair": pair, "strategy": dep.strategy, "result": msg})
            _watch_note(db, strat, dep.instrument, now, msg)
            continue
        df = bars_to_frame(res["candles"])
        df = df[df["complete"]]
        if len(df) < strat.warmup + 1:
            notes.append(f"{dep.instrument}: not enough candles.")
            report.append({"pair": pair, "strategy": dep.strategy, "result": "Not enough price history yet."})
            _watch_note(db, strat, dep.instrument, now, "Not enough price history yet.")
            continue
        bar_time = df.index[-1].to_pydatetime()
        if on_demand:
            if now - bar_time > timedelta(hours=2):  # market closed or prices behind: an old candle is no setup today
                report.append({"pair": pair, "strategy": dep.strategy, "result": "No fresh candle (market may be closed)."})
                continue
            old = ideas_mod.existing(db, dep.id, bar_time)
            if old is not None:
                report.append({"pair": pair, "strategy": dep.strategy, "result": f"Already found this hour ({old.status}).",
                               "idea_id": old.id})
                continue
        else:
            if dep.last_bar_time is not None and bar_time <= dep.last_bar_time:
                continue  # this bar was already handled (also after a restart)
            dep.last_bar_time = bar_time
            db.commit()
        arrays = strat.prepare(df, dep.params)
        sig = strat.signal(len(df) - 1, arrays, dep.params)
        assessed = _watch_record(db, strat, dep, df, arrays, now)
        if sig is None:
            report.append({"pair": pair, "strategy": dep.strategy,
                           "result": assessed["summary"] if assessed else "No setup on the latest candle."})
            continue
        if on_demand and db.scalar(select(Decision.id).where(Decision.strategy == dep.strategy, Decision.instrument == dep.instrument,
                                                             Decision.bar_time == bar_time, Decision.outcome == "approved").limit(1)):
            report.append({"pair": pair, "strategy": dep.strategy, "result": "Already traded this hour."})
            continue
        if getattr(strat, "stop_adds_spread", False) and "spread" not in df.columns:
            # live candles carry no spread: add today's spread to the stop buffer, as the rulebook says
            # ("below the sweep low - (0.1 x ATR + spread)"); the Lab used each candle's real spread
            qq = quotes.get(dep.instrument)
            if qq and qq.get("ask") and qq.get("bid"):
                from dataclasses import replace as _rep
                sig = _rep(sig, stop=sig.stop - sig.direction * (qq["ask"] - qq["bid"]))
        from app.analysis.indicators import atr as _atr
        a = _atr(df, 14).iloc[-1]
        atr_v = float(a) if a == a and a > 0 else None
        last_close = float(df["close"].iloc[-1])
        tested = _tested(db, dep)
        result, ev, acct_state, q = risk_check(db, broker, dep.instrument, dep.strategy, sig.direction, sig.stop, sig.target,
                                               last_close, atr_v, quotes, now, summary, broker_ok, broker_note, asking, tested,
                                               limit_entry=sig.entry)
        proposal = {"stop": sig.stop, "target": sig.target, "reason": sig.reason, "max_bars": sig.max_bars,
                    "entry_ref": result.entry, "units": result.units, "risk_usd": result.risk_usd,
                    "tested": tested, "atr": atr_v, "last_close": last_close}
        if sig.entry is not None:
            proposal["limit"] = {"entry": sig.entry, "invalid_close": sig.invalid_close}
        if not result.approved:
            _record(db, dep, bar_time, sig, "rejected", result.summary(), proposal, result.checks)
            failed = [c["detail"] for c in result.checks if not c["passed"]]
            report.append({"pair": pair, "strategy": dep.strategy,
                           "result": "Found a setup, but a safety check said no: " + "; ".join(failed[:2])})
            continue
        _explain(db, dep, strat, sig, proposal, result, acct_state, ev, broker, now)
        real = bool(getattr(broker, "live", False))
        proposal["plan"] = _plan(dep, strat, sig, proposal, result, ev, real)
        if dep.owner_choice and proposal["plan"]:
            if real:  # switched on by choice (not Lab-passed): never real money, whatever other switches say
                proposal["plan"]["verdict"] = "NO TRADE"
                proposal["plan"]["verdict_reason"] = (plan_mod.NO_TRADE_TEXT + " You switched this strategy on by your "
                                                      "choice without a passing Lab test, so it trades on paper, demo "
                                                      "and signals only, never real money.")
            else:
                plan_mod.your_choice_practice(proposal["plan"])
        if real and proposal["plan"] and plan_mod.blocks_real_money(proposal["plan"]) and st.system_state(db).real_unproven_at \
                and not dep.owner_choice:
            plan_mod.owner_choice(proposal["plan"])  # the user chose real money before the edge is proven (if allowed)
        if real and (proposal["plan"] is None or plan_mod.blocks_real_money(proposal["plan"])):
            why = (proposal["plan"] or {}).get("verdict_reason") or plan_mod.NO_TRADE_TEXT + " The trade plan could not be built."
            _record(db, dep, bar_time, sig, "no_edge", why, proposal, result.checks)
            report.append({"pair": pair, "strategy": dep.strategy, "result": why})
            continue
        ai_dec, ai_rec = None, None
        if dep.ai_review in ("advisory", "veto"):
            ai_dec, ai_rec = _ai_review(db, dep, sig, proposal, result, quotes, now, ev)
            if dep.ai_review == "veto" and ai_dec != "APPROVE":
                why = ai_rec.get("reasoning") or ai_rec.get("error") or ""
                outcome = "ai_rejected" if ai_dec == "REJECT" else "ai_wait"
                label = {"REJECT": "AI rejected", "WAIT": "AI said wait", "ERROR": "AI unavailable, so no trade (veto mode)"}[ai_dec]
                _record(db, dep, bar_time, sig, outcome, f"Risk engine approved; {label}. {why}".strip(), proposal,
                        result.checks, None, ai_dec, ai_rec)
                report.append({"pair": pair, "strategy": dep.strategy, "result": f"Found a setup, but the AI review said no ({label})."})
                continue
        if sig.entry is not None and not needs_tap:  # limit order (SLP): waits for its window, then goes to the broker
            from app.trading import limits
            po = limits.create(db, broker, dep, strat, sig, result, proposal, bar_time, now)
            report.append({"pair": pair, "strategy": dep.strategy,
                           "result": ("Setup found: " + limits.describe(po) + (" Placed at the broker." if po.status == "placed"
                                      else " Waits for its trading window." if po.status == "waiting" else f" {po.end_reason}"))
                           if po else "Already has a limit order for this candle."})
            continue
        db.refresh(system)  # read the owner's switch again right before anything could be sent
        if needs_tap or not ideas_mod.automatic(system):  # nothing is sent; the owner taps Approve or Reject
            note = "" if ai_dec is None else f" AI ({dep.ai_review}): {ai_dec}."
            idea = ideas_mod.create(db, dep, sig, result, proposal, bar_time, now)
            if idea is not None:
                _record(db, dep, bar_time, sig, "proposed", result.summary() + " Waiting for your Approve or Reject." + note,
                        proposal, result.checks, None, ai_dec, ai_rec)
                report.append({"pair": pair, "strategy": dep.strategy, "result": "Trade found: waiting for your Approve or Reject.",
                               "idea_id": idea.id})
            continue
        if isinstance(broker, RealBroker):  # short id, letters/digits/dash only, stable per bar
            coid = f"fxai-{dep.id}-{int(bar_time.timestamp())}"
        elif isinstance(broker, SignalBroker):
            from app.core.tenant import current_user_id
            coid = f"signal:{current_user_id(db) or 0}:{dep.strategy}:{dep.instrument}:{bar_time.isoformat()}"
        else:
            from app.core.tenant import current_user_id  # per user: two users may trade the same strategy and pair
            coid = f"paper:{current_user_id(db) or 0}:{dep.strategy}:{dep.instrument}:{bar_time.isoformat()}"
        note = "" if ai_dec is None else f" AI ({dep.ai_review}): {ai_dec}."
        meta = {"strategy": dep.strategy, "version": dep.version, "reason": sig.reason, "max_hours": sig.max_bars}
        try:
            with _exec_lock(db):
                pos = broker.open(client_order_id=coid, instrument=dep.instrument, direction=sig.direction, units=result.units,
                                  stop=sig.stop, target=sig.target, quote=q, now=now, meta=meta)
        except ExecutionBusy as e:
            _record(db, dep, bar_time, sig, "broker_rejected", f"Not sent: {e}{note}", proposal, result.checks, None, ai_dec, ai_rec)
            continue
        except BrokerRejected as e:
            _record(db, dep, bar_time, sig, "broker_rejected", f"Risk engine approved; {e}{note}", proposal, result.checks,
                    None, ai_dec, ai_rec)
            continue
        except BrokerUncertain as e:
            _record(db, dep, bar_time, sig, "unverified", f"Risk engine approved; order not confirmed: {e}{note}", proposal,
                    result.checks, None, ai_dec, ai_rec)
            notes.append(f"{dep.instrument}: order not confirmed yet; reconciliation will check.")
            continue
        except BrokerError as e:
            _record(db, dep, bar_time, sig, "broker_rejected", f"Risk engine approved; broker error: {e}{note}", proposal,
                    result.checks, None, ai_dec, ai_rec)
            continue
        save_memory(db, pos, proposal, q, now, "cycle")
        fill_note = (" Signal sent: you place this trade yourself." if isinstance(broker, SignalBroker)
                     else " Filled (simulated).") if pos.simulated else f" Filled at {broker.title}{' (REAL MONEY)' if broker.live else ' demo'}: trade {pos.broker_trade_id} at {float(pos.entry_price)}."
        _record(db, dep, bar_time, sig, "approved", result.summary() + fill_note + note, proposal,
                result.checks, pos.id, ai_dec, ai_rec)
    return notes


def snapshot(db: Session, quotes: dict, now: datetime, force: bool = False, summary=None) -> dict:
    _, info = st.account_state(db, quotes, now, summary)
    broker = st.system_state(db).broker
    if broker not in ("paper", "signals") and summary is None:
        return info  # no trustworthy broker numbers this cycle: do not store a snapshot
    last = db.scalar(select(EquitySnapshot).where(EquitySnapshot.broker == broker).order_by(EquitySnapshot.time.desc()).limit(1))
    if force or last is None or now - last.time >= timedelta(minutes=5):
        db.add(EquitySnapshot(time=now, balance=info["balance"], equity=info["equity"], open_positions=info["open_positions"],
                              broker=broker))
        db.commit()
    return info


def run_cycle(db: Session, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    quotes, err = _quotes(db)
    notes = [f"Prices unavailable: {err}"] if err else []
    calendar.refresh(db, now)
    from app.trading import limits
    paper = PaperBroker(db, get_settings().paper_slippage_pips)
    notes += limits.manage(db, paper, quotes, now)  # limit orders: fills and cancel rules
    notes += manage_positions(db, paper, quotes, now)  # leftover simulated positions are always managed
    notes += manage_trades(db, paper, quotes, now, "paper")
    signals = SignalBroker(db)
    notes += limits.manage(db, signals, quotes, now)
    notes += manage_positions(db, signals, quotes, now)  # signals are followed to their stop or target
    notes += manage_trades(db, signals, quotes, now, "signals")
    try:
        broker = make_broker(db)
    except BrokerError as e:
        broker, summary, ok, bnote = None, None, False, f"Broker: {e}"
        notes.append(bnote)
    else:
        summary, ok, bnote, bnotes = broker_check(db, broker, now)
        notes += bnotes
        if isinstance(broker, RealBroker) and summary is not None:
            notes += limits.manage(db, broker, quotes, now, summary, ok, bnote)
        notes += manage_broker_positions(db, broker, now)
        if isinstance(broker, RealBroker):
            notes += manage_trades(db, broker, quotes, now, broker.name)
    from app.trading.ideas import expire_old
    expire_old(db, now)  # trade ideas nobody approved in time
    from app.trading.safety import sweep  # emergency stop / loss-limit policy, before any new trade
    notes += sweep(db, quotes, now, summary if broker is not None else None)
    if broker is not None:
        try:
            notes += process_deployments(db, broker, quotes, now, summary, ok, bnote)
        finally:
            if hasattr(broker, "close_session"):
                broker.close_session()
    try:  # the watchlist (explanation only): only when CYCLE_RUNS_WATCHLIST is on; otherwise "Scan now" refreshes it
        from app.trading import watch
        if watch.AUTO and get_settings().cycle_runs_watchlist:
            watch.scan(db, broker, quotes, now, summary if broker is not None else None,
                       ok if broker is not None else False, bnote if broker is not None else "")
    except Exception:
        db.rollback()
        log.exception("watchlist scan failed")
    info = snapshot(db, quotes, now, summary=summary)
    sysrow = st.system_state(db)
    sysrow.runner_heartbeat_at = now
    sysrow.runner_message = "; ".join(notes)[:2000] if notes else "OK"
    db.commit()
    return {"time": now.isoformat(), "notes": notes, "account": info}
