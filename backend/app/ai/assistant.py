"""Chat assistant ("command center").

- Answers only from platform data, fetched through read-only tools.
- Its only actions make trading SAFER: pause new trades, switch on the emergency stop.
- One more: find_trades_for_approval ("I want to trade today") looks for trades and shows each one with
  Approve and Reject buttons. It cannot place anything: only the user's own tap on Approve does, and every
  check runs again at that moment.
  There is no tool to place or close trades, release the stop, turn trading on, change risk limits,
  or enable live trading, so the AI cannot do those things whatever it is asked.
- Slash commands (/status, /positions, /pause, /stop, /help) work without any AI.
"""
import json
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.intel.style import MENTOR_STYLE
from app.core.audit import audit
from app.db.models import BacktestRun, ChatMessage, Decision, Position
from app.market_data.instruments import ALL as MAJORS  # every catalogue instrument
from app.strategies import registry
from app.trading import state as st

MAX_STEPS = 6
HISTORY = 12

SYSTEM = MENTOR_STYLE + """

WHO YOU ARE: the tutor and assistant inside the user's Forex AI platform. You help them understand the forex
market, the platform's own analysis and trades, and whether their strategies are working, so that over time they
can supervise the trading system themselves. The account may be paper (pretend money), a practice account (demo
money) or real money: check get_account and always say which.

TOOLS AND FACTS:
- Get every platform fact by calling a tool. For questions about the market today, use get_daily_briefing or
  get_market_conditions; for "why did this trade lose", use review_closed_trade; for "is my strategy working",
  use get_strategy_health; for "why does the bot want to buy", use explain_trade_decision; for risk settings,
  use explain_risk; for words, use explain_term first and then add your own simple example if useful.
- For general forex questions (what is leverage, why do rates move currencies), you can teach from general
  knowledge, but don't state today's prices, news or events unless a tool gave them.

WHAT YOU CAN DO: only when the user clearly asks: pause new trades, or switch on the emergency stop (which also
closes all open trades). When the user says they want to trade (for example "I want to trade today", "find me a
trade"), call find_trades_for_approval. It looks at the strategies that passed the Lab with every risk check, and
each trade it finds appears under your answer with Approve and Reject buttons. Tell the user plainly what it found:
the pair, buy or sell, entry, stop loss, take profit, size, money at risk and the tested odds, and that nothing is
placed until they tap Approve. If it found nothing, say "no trade right now" with the reasons it gave, and that it
keeps looking until the trading day ends and sends an alert. Never say a trade was placed: you cannot place trades.
Never pressure the user to approve, and never promise a trade will win. If the user asks for a signal or a trade
in any words ("give me a signal", "can you take a trade", "send the signal here"), call find_trades_for_approval:
the trades it finds ARE the signals, shown right here in the chat. Never say you can't give signals in the chat.
You CANNOT place, change or close individual trades, release the emergency stop, switch trading on, change risk
limits or turn on real money. If asked, say so kindly and tell them which screen does it (Trading page,
Settings > Risk limits). Explanations never change any trade.

BROKERS: when the user asks how to add or connect a broker (OANDA, Capital.com, MetaTrader, cTrader), call
get_broker_options, explain the steps in plain words, and call get_add_broker_link so a button to the right form
appears under your answer. Only brokers listed as available can be added; for others, say the platform owner has to
switch them on. NEVER ask for, accept or repeat API keys, tokens or passwords in chat: they are typed only into the
form in Settings. The bot trades through whichever account the user picks on the Trading page.

SIGNALS: "Signals only" on the Trading page sends nothing to any broker. The user types their own account balance and
gets each approved trade as a signal (pair, buy or sell, entry, stop loss, take profit, size in lots) to place by hand.
Gold and silver signals need prices: if the platform's price feed lacks them, a connected Capital.com demo account (free)
supplies them, prices only. Never promise a signal will win: signals only come from strategies that passed the Lab,
and their tested odds are past results, not a guarantee."""


def _tool(name, description, props=None, required=None):
    params = {"type": "object", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


TOOLS = [
    _tool("get_system_status", "Trading mode, new-trades switch, emergency stop, runner health, build phase."),
    _tool("get_account", "Simulated account: balance, equity, open P/L, today's and this week's P/L, drawdown, margin used."),
    _tool("get_open_positions", "Open simulated positions with entry, stop, target and open P/L."),
    _tool("get_recent_trades", "Most recent closed simulated trades.", {"limit": {"type": "integer"}}),
    _tool("get_decisions", "Recent trade decisions (approved, rejected by risk rules, or blocked by the AI) with reasons.",
          {"limit": {"type": "integer"}, "instrument": {"type": "string", "description": "e.g. EUR_USD"}}),
    _tool("get_market_analysis", "Multi-timeframe analysis and trade conditions for one pair.",
          {"instrument": {"type": "string", "enum": MAJORS}}, ["instrument"]),
    _tool("get_market_overview", "Short analysis summary for all 7 major pairs."),
    _tool("get_calendar", "High-impact economic events coming up.", {"days": {"type": "integer"}}),
    _tool("get_lab_results", "Latest Strategy Lab validation results (historical simulations).",
          {"strategy": {"type": "string"}, "instrument": {"type": "string"}}),
    _tool("get_performance", "Paper-trading performance statistics and which risk rules block trades most."),
    _tool("get_risk_settings", "Current risk limits (read only)."),
    _tool("get_daily_briefing", "Today's plain market briefing: strongest/weakest currencies, biggest moves, each pair's "
          "condition, important news in the next 24 hours, reasons to be careful. Built from live data."),
    _tool("get_market_conditions", "Each pair's market condition (trending up/down, sideways, jumpy, quiet, possible "
          "breakout or turn, unusual move) in plain words with the numbers behind it, plus currency strength."),
    _tool("get_strategy_health", "Is each running strategy behaving like its Lab test? Results kept separate for paper, "
          "practice and real money, with status, reasons and how it did in each market condition."),
    _tool("explain_trade_decision", "Plain explanation of one trade decision: why the system wanted it, what supports it, "
          "what could make it fail, stop, target, money at risk, news. Use get_decisions first to find the id.",
          {"decision_id": {"type": "integer"}}, ["decision_id"]),
    _tool("review_closed_trade", "Plain review of one closed trade: why it was entered, what the price did, why it "
          "closed, execution, and what can be learned. Use get_recent_trades first to find the id.",
          {"position_id": {"type": "integer"}}, ["position_id"]),
    _tool("explain_risk", "What risk settings mean in dollars for this account (risk per trade, size, leverage, margin, "
          "loss limits). Without arguments it uses the current settings.",
          {"risk_per_trade_pct": {"type": "number"}, "stop_pips": {"type": "number"},
           "instrument": {"type": "string", "enum": MAJORS}}),
    _tool("explain_term", "The platform's plain glossary entry for a trading word (pip, leverage, margin, stop loss, "
          "drawdown, win rate, profit factor, breakout...).", {"term": {"type": "string"}}, ["term"]),
    _tool("get_economic_events_explained", "Upcoming economic news with what each release is, why it matters, what the "
          "market expects, and cautions. The free calendar has no actual results.", {"days": {"type": "integer"}}),
    _tool("get_broker_options", "Which brokers can be added on this platform, what each one needs, and the user's "
          "connected broker accounts (names, demo or real money, working or not; never any keys)."),
    _tool("get_add_broker_link", "Shows the user a button that opens Settings with the Add account form for this "
          "broker. It changes nothing by itself; the user types their details into the form.",
          {"broker": {"type": "string", "enum": ["oanda", "capital", "exness", "metaapi", "ctrader"]}}, ["broker"]),
    _tool("find_trades_for_approval", "The user wants to trade now or today: look for trades from the strategies that "
          "passed the Lab, with every risk check. Each trade found is shown to the user with Approve and Reject buttons; "
          "NOTHING is placed by this tool. Also keeps looking (and alerts the user) until the trading day ends."),
    _tool("get_trade_plans", "Recent trade plans: verdict (TRADE / PRACTICE ONLY / NO TRADE / YOUR CHOICE), entry zone, "
          "stop, target, honest confidence from unseen-data Lab results, evidence for/against, news. Use it to explain "
          "why a trade was or wasn't taken.", {"limit": {"type": "integer"}, "instrument": {"type": "string"}}),
    _tool("get_trade_memory", "What worked so far, from REAL closed trades only (never invented): results grouped by "
          "market type, session, plan verdict and confidence, kept apart for paper, demo, real money and signals, plus "
          "the most recent trades with their market type, slippage and exit.", {"limit": {"type": "integer"}}),
    _tool("get_my_strategies", "The user's OWN strategies (from a YouTube video, their own words, or a file): name, "
          "where it came from, the rules in plain English, draft/approved, and anything the AI could not copy. Read-only.",
          {}),
    _tool("get_strategy_on_chart", "Where one strategy's rules were met on recent finished 1-hour candles of a pair "
          "(the same arrows the chart shows), newest last. A match is not a result and not a trade.",
          {"strategy": {"type": "string", "description": "strategy key, e.g. custom_3 or trend_following"},
           "instrument": {"type": "string", "description": "e.g. EUR_USD"}}, ["strategy", "instrument"]),
    _tool("suggest_stop_change", "SUGGEST moving one open trade's stop loss to LESS risk (up for a buy, down for a sell). "
          "Nothing changes until the user taps Approve on the Trading page; plain-code rules check it again then. "
          "Use get_open_positions first for the id and current stop.",
          {"position_id": {"type": "integer"}, "new_stop": {"type": "number"}, "reason": {"type": "string"}},
          ["position_id", "new_stop", "reason"]),
    _tool("pause_new_trades", "SAFE ACTION: stop new trades from opening. Use only when the user asks.",
          {"reason": {"type": "string"}}, ["reason"]),
    _tool("activate_emergency_stop", "SAFE ACTION: switch on the emergency stop. This blocks new trades AND closes every open trade at the market price. Use only when the user clearly asks for the emergency stop.",
          {"reason": {"type": "string"}}, ["reason"]),
]


def _quotes(db=None):
    from app.trading.cycle import _quotes
    return _quotes(db)[0]


NEEDS = {
    "oanda": "OANDA account number and an API token from OANDA's Hub (My Account, Manage API Access).",
    "exness": "An Exness trading account number plus an API key id and private key from Exness Key Management (official "
              "Exness Trader API). Only fully verified 'Exness trading accounts' can make API keys; standard MetaTrader "
              "accounts can't. New: not yet tested with a real Exness account.",
    "capital": "Capital.com sign-in email, an API key from Settings > API integrations, and the password chosen for that key. Forex, gold and silver.",
    "metaapi": "MetaTrader 4 or 5 login number, trading password and server name from the broker. Works with most MetaTrader brokers.",
    "ctrader": "A cTrader ID: the user signs in on cTrader's own page and ticks the accounts to allow.",
}


def _broker_options(db: Session) -> dict:
    from app.brokers.service import TITLES, as_dict, kinds_available
    from app.core.config import get_settings
    from app.db.models import BrokerAccount
    kinds = kinds_available()
    s = st.system_state(db)
    rows = db.scalars(select(BrokerAccount).order_by(BrokerAccount.id)).all()
    mine = []
    for r in rows:
        d = as_dict(r, s.broker_account_id if s.broker != "paper" else None)
        mine.append({k: d[k] for k in ("title", "label", "environment", "currency", "check_error", "active")})
    return {"brokers": [{"broker": k, "name": TITLES[k], "available_here": bool(kinds.get(k)), "needs": NEEDS[k]} for k in TITLES],
            "real_money_allowed_on_platform": get_settings().live_trading_enabled,
            "connected_accounts": mine, "trading_on": s.broker,
            "where": "Settings > Broker accounts > Add account; then pick the account on the Trading page."}


SECRET_RE = re.compile(r"(?=[A-Za-z0-9_-]{20,})(?=[^\s]*\d)(?=[^\s]*[A-Za-z])[A-Za-z0-9_-]{20,}")
SECRET_WORDS = re.compile(r"\b(api|key|token|password|passwd|secret|login)\b", re.I)


def looks_like_secret(text: str) -> bool:
    """A long key-like string next to words like 'token' or 'password': keep it out of chat and the AI."""
    return bool(SECRET_WORDS.search(text) and SECRET_RE.search(text))


def run_tool(db: Session, name: str, args: dict, user_email: str, actions: list) -> dict:
    now = datetime.now(timezone.utc)
    try:
        if name == "get_broker_options":
            return _broker_options(db)
        if name == "get_add_broker_link":
            from app.brokers.service import TITLES, kinds_available
            kind = str(args.get("broker", ""))
            if kind not in TITLES:
                return {"error": "Unknown broker."}
            if not kinds_available().get(kind):
                return {"done": False, "why": f"{TITLES[kind]} isn't switched on for this platform yet. The owner has to add its keys."}
            actions.append(f"link:/settings?add={kind}|Add a {TITLES[kind]} account")
            return {"done": True, "note": "A button to the form is shown under your answer."}
        if name == "get_system_status":
            s = st.system_state(db)
            hb = s.runner_heartbeat_at
            from app.system.routes import PHASE
            return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": s.emergency_stop,
                    "runner_last_seen_seconds": None if hb is None else round((now - hb).total_seconds()),
                    "runner_note": s.runner_message, "phase": PHASE}
        if name == "get_account":
            from app.intel.plain import SOURCES, source_of_broker
            _, info = st.account_state(db, _quotes(db), now)
            return info | {"money": SOURCES[source_of_broker(info.get("broker"))]}
        if name == "get_open_positions":
            from app.trading.routes import _pos
            q = _quotes(db)
            return {"positions": [_pos(p, q) for p in db.scalars(select(Position).where(Position.status == "open")).all()]}
        if name == "get_recent_trades":
            from app.trading.routes import _pos
            n = max(1, min(int(args.get("limit", 10)), 30))
            rows = db.scalars(select(Position).where(Position.status == "closed").order_by(Position.id.desc()).limit(n)).all()
            from app.intel.plain import SOURCES, source_of_broker
            return {"trades": [_pos(p) | {"money": SOURCES[source_of_broker(p.broker)]} for p in rows]}
        if name == "get_decisions":
            n = max(1, min(int(args.get("limit", 10)), 30))
            q = select(Decision).order_by(Decision.id.desc()).limit(n)
            if args.get("instrument"):
                q = q.where(Decision.instrument == str(args["instrument"]).upper().replace("/", "_"))
            return {"decisions": [{"id": d.id, "time": d.created_at.isoformat(), "strategy": d.strategy, "instrument": d.instrument,
                                   "direction": "buy" if d.direction == 1 else "sell", "outcome": d.outcome, "reason": d.reason,
                                   "failed_rules": [c["name"] for c in d.checks if not c["passed"]],
                                   "ai": d.ai_decision, "ai_reasoning": (d.ai_record or {}).get("reasoning")}
                                  for d in db.scalars(q).all()]}
        if name == "get_market_analysis":
            from app.analysis import conditions
            from app.analysis.service import analyse_instrument
            from app.calendar import service as cal
            inst = str(args.get("instrument", "")).upper().replace("/", "_")
            if inst not in MAJORS:
                return {"error": f"Unknown pair {inst}"}
            a = analyse_instrument(db, inst)
            prices = _quotes(db)
            cond = conditions.evaluate(inst, prices.get(inst), a, cal.event_risk(db, inst.split("_"), now), now)
            from app.analysis import scanner
            return {"summary": a["summary"], "alignment": a["alignment"], "status": cond["status"],
                    "checks": cond["checks"], "setup_ideas": [{k: c[k] for k in ("setup", "direction", "evidence", "against")}
                                                              for c in scanner.scan(inst, a)],
                    "note": "setup ideas are untested; they are not trade signals"}
        if name == "get_market_overview":
            from app.market_data.watch import enabled as _enabled
            from app.analysis.service import analyse_instrument
            return {"pairs": [{"instrument": i, "summary": (a := analyse_instrument(db, i))["summary"],
                               "alignment": a["alignment"]} for i in _enabled(db)]}
        if name == "get_calendar":
            from app.calendar import service as cal
            d = max(1, min(int(args.get("days", 2)), 7))
            if not cal.configured():
                return {"error": "Economic calendar is not connected."}
            return {"events": cal.upcoming(db, now, d)}
        if name == "get_lab_results":
            q = select(BacktestRun).order_by(BacktestRun.id.desc()).limit(60)
            rows, seen = [], set()
            for r in db.scalars(q).all():
                if (r.strategy, r.instrument) in seen:
                    continue
                names = {r.strategy, registry.name_of(db, r.strategy).lower()}
                if args.get("strategy") and str(args["strategy"]).lower() not in names:
                    continue
                if args.get("instrument") and str(args["instrument"]).upper().replace("/", "_") != r.instrument:
                    continue
                seen.add((r.strategy, r.instrument))
                oos = r.summary.get("out_of_sample", {})
                rows.append({"run_id": r.id, "strategy": r.strategy, "instrument": r.instrument, "verdict": r.verdict,
                             "unseen_trades": oos.get("trades"), "unseen_expectancy_r": oos.get("expectancy_r"),
                             "unseen_profit_factor": oos.get("profit_factor"), "reasons": r.summary.get("reasons", [])[:6]})
            return {"results": rows, "label": "historical simulation, not a guarantee"}
        if name == "get_performance":
            from app.trading.routes import analytics
            a = analytics(source=None, db=db, _=None)  # the account in use now; other sources listed separately
            return {k: a.get(k) for k in ("source", "label", "metrics", "by_strategy", "by_pair", "by_session", "by_month",
                                          "rejection_reasons", "sources", "compare")}
        if name == "get_risk_settings":
            from app.trading.routes import _risk_dict
            return _risk_dict(st.risk_settings(db))
        if name == "get_daily_briefing":
            from app.intel import briefing
            b = briefing.get(db)
            return {k: b.get(k) for k in ("headline", "confirmed", "possible", "view", "cautions", "created_at", "written_by")} | {
                "facts": {k: b["facts"].get(k) for k in ("strength_today", "movers_today", "events_24h", "pairs")}}
        if name == "get_market_conditions":
            from app.intel.routes import conditions as conds
            r = conds(db=db, _=None)
            return {"pairs": [{k: p.get(k) for k in ("instrument", "label_text", "labels", "headline", "details", "evidence", "source")}
                              for p in r["pairs"]], "strength": r["strength"]}
        if name == "get_strategy_health":
            from app.intel import health
            return health.report(db)
        if name == "explain_trade_decision":
            from app.intel.routes import explain_decision
            return explain_decision(int(args.get("decision_id", 0)), db=db, _=None)
        if name == "review_closed_trade":
            from app.intel.routes import review
            return review(int(args.get("position_id", 0)), db=db, _=None)
        if name == "explain_risk":
            from app.intel.routes import RiskIn, risk_explain
            rs = st.risk_settings(db)
            body = RiskIn(risk_per_trade_pct=float(args.get("risk_per_trade_pct") or rs.risk_per_trade_pct),
                          max_daily_loss_pct=float(rs.max_daily_loss_pct), max_weekly_loss_pct=float(rs.max_weekly_loss_pct),
                          max_drawdown_pct=float(rs.max_drawdown_pct), max_open_positions=rs.max_open_positions,
                          max_leverage=float(rs.max_leverage), stop_pips=float(args.get("stop_pips") or 20),
                          instrument=str(args.get("instrument") or "EUR_USD"))
            return risk_explain(body, db=db, _=None)
        if name == "explain_term":
            from app.intel.plain import lookup
            return lookup(str(args.get("term", ""))) or {"not_in_glossary": True,
                                                         "note": "Not in the glossary; explain it simply yourself."}
        if name == "get_economic_events_explained":
            from app.intel.routes import calendar_explained
            return calendar_explained(days=max(1, min(int(args.get("days", 2)), 7)), db=db, _=None)
        if name == "find_trades_for_approval":
            from app.trading import ideas
            res = ideas.find_now(db, datetime.now(timezone.utc), f"assistant (for {user_email})")
            for i in res.get("ideas", []):
                actions.append(f"idea:{i['id']}")
            return res
        if name == "get_trade_plans":
            n = max(1, min(int(args.get("limit", 10)), 30))
            q = select(Decision).order_by(Decision.id.desc()).limit(200)
            if args.get("instrument"):
                q = q.where(Decision.instrument == str(args["instrument"]).upper().replace("/", "_"))
            out = []
            for d in db.scalars(q).all():
                p = (d.proposal or {}).get("plan")
                if p:
                    out.append({"decision_id": d.id, "time": d.created_at.isoformat(), "outcome": d.outcome} |
                               {k: p.get(k) for k in ("verdict", "verdict_reason", "pair", "side", "timeframe", "strategy_name",
                                                       "entry_zone", "stop", "target", "reward_to_risk", "risk_usd", "regime_text",
                                                       "evidence_for", "evidence_against", "invalidation", "event_risk", "confidence")})
                if len(out) >= n:
                    break
            return {"plans": out, "note": "Confidence comes only from the Strategy Lab's results on unseen prices."}
        if name == "get_my_strategies":
            from app.lab.custom import _out
            from app.db.models import CustomStrategy
            rows = db.scalars(select(CustomStrategy).where(CustomStrategy.status != "discarded")
                              .order_by(CustomStrategy.id.desc()).limit(30)).all()
            items = []
            for r in rows:
                o = _out(r)
                n = o["notes"]
                items.append({"key": o["key"], "name": o["name"], "status": o["status"],
                              "source": "video" if r.source_url.startswith("http") else
                                        ("file" if r.source_url.startswith("file:") else "written by the user"),
                              "summary": o["summary"], "rules": o["plain"], "problem": o["problem"],
                              "not_copied": n.get("why_not"), "unclear": n.get("unclear"),
                              "not_read_yet": n.get("failed")})
            return {"strategies": items, "note": "Drafts can be seen on the chart but only approved strategies that pass "
                                                 "the Strategy Lab can be traded."}
        if name == "get_strategy_on_chart":
            from fastapi import HTTPException
            from app.lab.custom import chart_signals
            try:
                r = chart_signals(str(args.get("strategy", "")), str(args.get("instrument", "")), 300, db, None)
            except HTTPException as e:
                return {"error": e.detail}
            return r | {"markers": r["markers"][-10:]}
        if name == "get_trade_memory":
            from app.trading.analytics import group, source_of
            n = max(1, min(int(args.get("limit", 10)), 30))
            closed = db.scalars(select(Position).where(Position.status == "closed").order_by(Position.closed_at)).all()
            by_source = {}
            for src in ("paper", "demo", "real", "signals"):
                ps = [p for p in closed if source_of(p.broker) == src]
                if not ps:
                    continue
                mem = lambda p, k: (p.memory or {}).get(k) or "not recorded"  # noqa: E731
                by_source[src] = {"trades": len(ps),
                                  "by_market_type": group(ps, lambda p: mem(p, "regime")),
                                  "by_session": group(ps, lambda p: ", ".join((p.memory or {}).get("sessions") or []) or "not recorded"),
                                  "by_plan_verdict": group(ps, lambda p: mem(p, "plan_verdict")),
                                  "by_confidence": group(ps, lambda p: mem(p, "confidence"))}
            recent = [{"position_id": p.id, "pair": p.instrument.replace("_", "/"), "source": source_of(p.broker),
                       "strategy": p.strategy, "r": None if p.r is None else float(p.r), "exit": p.exit_reason,
                       "market_type": (p.memory or {}).get("regime"), "entry_slippage_pips": (p.memory or {}).get("slippage_pips"),
                       "closed_at": p.closed_at.isoformat() if p.closed_at else None} for p in closed[-n:][::-1]]
            return {"by_source": by_source, "recent": recent,
                    "note": "From real closed trades only. Trades opened before trade memory existed show 'not recorded'. "
                            "Few trades say very little; don't draw conclusions from under 30."}
        if name == "suggest_stop_change":
            from app.trading import stops
            try:
                sug = stops.suggest(db, int(args["position_id"]), float(args["new_stop"]), str(args.get("reason", "")),
                                    _quotes(db), datetime.now(timezone.utc))
            except stops.StopError as e:
                return {"done": False, "why": str(e)}
            actions.append("link:/trading|Review the stop change")
            return {"done": True, "suggestion_id": sug.id, "note": "Waiting for the user's Approve on the Trading page. "
                    "Nothing has changed yet; the stop rules are checked again when they approve."}
        if name == "pause_new_trades":
            s = st.system_state(db)
            s.new_trades_enabled = False
            db.commit()
            audit(db, f"assistant (for {user_email})", "system.new_trades", on=False, reason=str(args.get("reason", ""))[:200])
            actions.append("Paused new trades")
            return {"done": True, "new_trades_enabled": False}
        if name == "activate_emergency_stop":
            from app.trading.safety import activate_emergency_stop
            res = activate_emergency_stop(db, f"assistant (for {user_email})", str(args.get("reason", ""))[:200])
            actions.append("Emergency stop ON")
            if res["closed"]:
                actions.append(f"Closed {len(res['closed'])} open trade(s)")
            return {"done": True, "emergency_stop": True, "trades_closed": len(res["closed"]),
                    "trades_still_open": [f["instrument"] for f in res["failed"]]}
        return {"error": f"Unknown tool {name}. The assistant has no such ability."}
    except Exception as e:  # a tool failure is reported to the model, never crashes the chat
        db.rollback()
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


# ---------------- slash commands (no AI needed) ----------------

TRADE_RE = re.compile(
    r"\b(i\s*(want|wanna|would like|'d like|need)\s+(to\s+)?(trade|take\s+a\s+trade)"
    r"|find\s+(me\s+)?(a\s+)?(trade|trades|signal|signals|setup)"
    r"|let'?s\s+trade"
    r"|any\s+(trades?|signals?|setups?)\b"
    r"|(take|place|open|make)\s+(a\s+|me\s+a\s+)?trades?\b"
    r"|trade\s+for\s+me"
    r"|(give|send|show|get)\s+(me\s+)?(a\s+|the\s+|some\s+|any\s+)?(trade\s+)?(signals?|trades?|setups?)"
    r"|signals?\s+(here|now|today|in\s+(the\s+)?chat)"
    r")", re.I)

# Explanations still go to the tutor ("how do I trade gold?", "what is a signal?"). "Can you give me a signal" is a
# request, so only "can I" / "could I" style questions are kept out.
QUESTION_START = ("how", "what", "why", "when", "where", "which", "who", "is ", "are ", "can i ", "could i ", "should ",
                  "do ", "does ", "would ", "explain", "tell me about", "meaning of")


def _wants_to_trade(text: str) -> bool:
    """"I want to trade today", "can you give signal here in the chat" and the like: run the trade search directly,
    so it works even when the AI is busy and the answer never depends on the AI choosing a tool."""
    t = text.strip().lower()
    return bool(TRADE_RE.search(t)) and not t.startswith(QUESTION_START) and len(t) <= 160


def trade_reply(res: dict) -> str:
    """Plain words for what the trade search found. Used without the AI too."""
    if not res.get("ok"):
        return res.get("why", "I couldn't look for trades right now.")
    lines = []
    if res["ideas"]:
        lines.append(f"I found {len(res['ideas'])} trade{'s' if len(res['ideas']) > 1 else ''} for your {res['account']} account. "
                     "Nothing is placed until you tap Approve.")
        for i in res["ideas"]:
            tgt = f", take profit {i['target']}" if i["target"] is not None else ""
            lines.append(f"- {i['side']} {i['pair']}: entry about {i['entry']}, stop loss {i['stop']}{tgt}, "
                         f"{i['lots']:.2f} lots, about ${i['risk_usd']:,.2f} at risk. {i['odds'] or ''}".strip())
        lines.append("Each one expires in about 10 minutes, and every check runs again when you approve.")
    else:
        lines.append("No trade right now. That's normal: the bot only trades when a tested setup appears and every safety check passes.")
        for c in res.get("checked", [])[:6]:
            lines.append(f"- {c['pair']} ({c['strategy']}): {c['result']}")
    until = res.get("asking_until")
    if until:
        t = datetime.fromisoformat(until)
        if t.year >= 9999:
            lines.append("I'll keep looking and send you an alert with Approve or Reject when one fits. Every trade waits "
                         "for your tap until you switch automatic trading on yourself.")
        else:
            lines.append(f"I'll keep looking until {t:%H:%M} UTC and send you an alert with Approve or Reject when one "
                         "fits. Every trade waits for your tap until then.")
    return "\n".join(lines)


HELP = ("Commands: /status (mode, stop, runner), /positions (open trades), /account (balance and P/L), "
        "/trade (find trades to approve or reject), "
        "/briefing (today's market), /explain <word> (e.g. /explain leverage), "
        "/pause (stop new trades), /stop (emergency stop: also closes open trades), /help. "
        "Anything else is answered by the AI.")


def command(db: Session, text: str, user_email: str) -> tuple[str, list]:
    cmd = text.strip().split()[0].lower()
    actions: list = []
    if cmd == "/help":
        return HELP, actions
    if cmd == "/status":
        r = run_tool(db, "get_system_status", {}, user_email, actions)
        runner = "not seen yet" if r["runner_last_seen_seconds"] is None else f"last cycle {r['runner_last_seen_seconds']}s ago"
        return (f"Mode: {r['mode'].replace('_', ' ')}. New trades: {'on' if r['new_trades_enabled'] else 'off'}. "
                f"Emergency stop: {'ON' if r['emergency_stop'] else 'off'}. Runner: {runner}."), actions
    if cmd == "/account":
        a = run_tool(db, "get_account", {}, user_email, actions)
        return (f"Simulated account: balance ${a['balance']:,.2f}, equity ${a['equity']:,.2f}, open P/L ${a['unrealised']:,.2f}, "
                f"today ${a['today_pnl']:,.2f}, drawdown {a['drawdown_pct']}%."), actions
    if cmd == "/positions":
        ps = run_tool(db, "get_open_positions", {}, user_email, actions)["positions"]
        if not ps:
            return "No open positions.", actions
        lines = [f"{'Buy' if p['direction'] == 1 else 'Sell'} {p['instrument'].replace('_', '/')} {p['units']:,} units at {p['entry_price']}, "
                 f"stop {p['stop']}, target {p['target']}, open P/L {p.get('unrealised_usd')}" for p in ps]
        return "Open positions (simulated):\n" + "\n".join(lines), actions
    if cmd == "/explain":
        from app.intel.plain import lookup
        word = text.strip()[len("/explain"):].strip()
        hit = lookup(word) if word else None
        if not hit:
            return ("I don't have that word in my glossary yet. Ask it as a normal question and the AI will explain it."
                    if word else "Add a word, for example: /explain leverage"), actions
        return f"{hit['meaning']}\n\nExample: {hit['example']}", actions
    if cmd == "/briefing":
        from app.intel import briefing
        b = briefing.get(db)
        parts = [b["headline"], *b.get("confirmed", []), *b.get("cautions", []), b.get("view", "")]
        return "\n".join(p for p in parts if p), actions
    if cmd == "/trade":
        res = run_tool(db, "find_trades_for_approval", {}, user_email, actions)
        return trade_reply(res), actions
    if cmd == "/pause":
        run_tool(db, "pause_new_trades", {"reason": "/pause command"}, user_email, actions)
        return "Done. New trades are paused. Open positions keep their stops and targets. Switch new trades back on from the Trading page.", actions
    if cmd == "/stop":
        run_tool(db, "activate_emergency_stop", {"reason": "/stop command"}, user_email, actions)
        return ("Done. Emergency stop is ON. No new trades will open, and open trades are being closed at the market price. "
                "Release it from the sidebar button when you are ready."), actions
    return f"Unknown command {cmd}. {HELP}", actions


# ---------------- AI chat ----------------

def chat(db: Session, text: str, user_email: str) -> ChatMessage:
    if not text.strip().startswith("/") and looks_like_secret(text):
        db.add(ChatMessage(role="user", content=SECRET_RE.sub("[hidden]", text[:4000]), source="ai"))
        msg = ChatMessage(role="assistant", source="command", tools_used=[], actions=["link:/settings|Open Broker accounts"],
                          content="That looks like a key, token or password, so I hid it and didn't send it to the AI. "
                                  "Please type broker keys only into the form in Settings > Broker accounts. If it was a real "
                                  "key, it's safest to make a new one at your broker and delete this one.")
        db.add(msg)
        db.commit()
        return msg
    db.add(ChatMessage(role="user", content=text[:4000], source="command" if text.startswith("/") else "ai"))
    db.commit()
    if text.strip().startswith("/") or _wants_to_trade(text):
        reply, actions = command(db, "/trade" if _wants_to_trade(text) else text, user_email)
        msg = ChatMessage(role="assistant", content=reply, tools_used=[], actions=actions, source="command")
        db.add(msg)
        db.commit()
        return msg

    hist = db.scalars(select(ChatMessage).order_by(ChatMessage.id.desc()).limit(HISTORY + 1)).all()[::-1][:-1]
    contents = [{"role": "user" if m.role == "user" else "model", "parts": [{"text": m.content}]} for m in hist]
    contents.append({"role": "user", "parts": [{"text": text[:4000]}]})
    used, actions, reply = [], [], ""
    try:
        for _ in range(MAX_STEPS):
            resp = llm.call(db, SYSTEM, contents, tools=TOOLS, fallback=True)
            if not resp.function_calls:
                reply = resp.text.strip() or "I could not produce an answer."
                break
            contents.append(resp.raw_content)  # keep the model turn exactly as received (thought signatures)
            parts = []
            for fc in resp.function_calls:
                used.append(fc["name"])
                result = run_tool(db, fc["name"], fc.get("args") or {}, user_email, actions)
                parts.append({"functionResponse": {"name": fc["name"], "response": json.loads(json.dumps(result, default=str))}})
            contents.append({"role": "user", "parts": parts})
        else:
            reply = "I needed too many steps to answer. Please ask a narrower question."
    except llm.LLMError as e:
        reply = (f"Sorry, I couldn't answer that just now. {e}\n\n"
                 "These still work without the AI: /briefing (today's market), /status, /account, /positions.")
    msg = ChatMessage(role="assistant", content=reply, tools_used=list(dict.fromkeys(used)), actions=actions, source="ai")
    db.add(msg)
    db.commit()
    return msg
