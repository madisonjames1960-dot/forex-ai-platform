"""Chat assistant ("command center").

- Answers only from platform data, fetched through read-only tools.
- Its only actions make trading SAFER: pause new trades, switch on the emergency stop.
  There is no tool to place or close trades, release the stop, turn trading on, change risk limits,
  or enable live trading, so the AI cannot do those things whatever it is asked.
- Slash commands (/status, /positions, /pause, /stop, /help) work without any AI.
"""
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.core.audit import audit
from app.db.models import BacktestRun, ChatMessage, Decision, Position
from app.market_data.instruments import MAJORS
from app.strategies import registry
from app.trading import state as st

MAX_STEPS = 6
HISTORY = 12

SYSTEM = """You are the assistant inside the owner's Forex trading platform (paper trading only for now).
Answer in simple, plain English. Be brief and clear. Explain trading terms for beginners when asked.

Rules:
- Get facts ONLY by calling the tools. Never invent prices, trades, results or news.
- Mark what is verified platform data and what is your opinion or estimate. Start opinions with "My view:".
- No one can reliably predict the market. Never promise profit. Backtests and paper results are simulations.
- You can do only two actions, and only when the user clearly asks: pause new trades, or switch on the
  emergency stop. You CANNOT place, change or close trades, release the emergency stop, switch trading on,
  change risk limits, or turn on live trading. If asked, say so and tell the user which screen does it
  (Trading page, Settings > Risk limits).
- If a tool returns an error or no data, say so plainly."""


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
    _tool("pause_new_trades", "SAFE ACTION: stop new trades from opening. Use only when the user asks.",
          {"reason": {"type": "string"}}, ["reason"]),
    _tool("activate_emergency_stop", "SAFE ACTION: switch on the emergency stop. This blocks new trades AND closes every open trade at the market price. Use only when the user clearly asks for the emergency stop.",
          {"reason": {"type": "string"}}, ["reason"]),
]


def _quotes():
    from app.trading.cycle import _quotes
    return _quotes()[0]


def run_tool(db: Session, name: str, args: dict, user_email: str, actions: list) -> dict:
    now = datetime.now(timezone.utc)
    try:
        if name == "get_system_status":
            s = st.system_state(db)
            hb = s.runner_heartbeat_at
            from app.system.routes import PHASE
            return {"mode": s.mode, "new_trades_enabled": s.new_trades_enabled, "emergency_stop": s.emergency_stop,
                    "runner_last_seen_seconds": None if hb is None else round((now - hb).total_seconds()),
                    "runner_note": s.runner_message, "phase": PHASE}
        if name == "get_account":
            _, info = st.account_state(db, _quotes(), now)
            return info
        if name == "get_open_positions":
            from app.trading.routes import _pos
            q = _quotes()
            return {"positions": [_pos(p, q) for p in db.scalars(select(Position).where(Position.status == "open")).all()]}
        if name == "get_recent_trades":
            from app.trading.routes import _pos
            n = max(1, min(int(args.get("limit", 10)), 30))
            rows = db.scalars(select(Position).where(Position.status == "closed").order_by(Position.id.desc()).limit(n)).all()
            return {"trades": [_pos(p) for p in rows], "label": "simulated"}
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
            prices = _quotes()
            cond = conditions.evaluate(inst, prices.get(inst), a, cal.event_risk(db, inst.split("_"), now), now)
            from app.analysis import scanner
            return {"summary": a["summary"], "alignment": a["alignment"], "status": cond["status"],
                    "checks": cond["checks"], "setup_ideas": [{k: c[k] for k in ("setup", "direction", "evidence", "against")}
                                                              for c in scanner.scan(inst, a)],
                    "note": "setup ideas are untested; they are not trade signals"}
        if name == "get_market_overview":
            from app.analysis.service import analyse_instrument
            return {"pairs": [{"instrument": i, "summary": (a := analyse_instrument(db, i))["summary"],
                               "alignment": a["alignment"]} for i in MAJORS]}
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
            a = analytics(db=db, _=None)
            return {k: a[k] for k in ("metrics", "by_strategy", "by_pair", "by_session", "rejection_reasons", "label")}
        if name == "get_risk_settings":
            from app.trading.routes import _risk_dict
            return _risk_dict(st.risk_settings(db))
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

HELP = ("Commands: /status (mode, stop, runner), /positions (open trades), /account (balance and P/L), "
        "/pause (stop new trades), /stop (emergency stop), /help. Anything else is answered by the AI.")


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
    db.add(ChatMessage(role="user", content=text[:4000], source="command" if text.startswith("/") else "ai"))
    db.commit()
    if text.strip().startswith("/"):
        reply, actions = command(db, text, user_email)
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
            resp = llm.call(db, SYSTEM, contents, tools=TOOLS)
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
        reply = f"The AI is not available: {e} You can still use commands: {HELP}"
    msg = ChatMessage(role="assistant", content=reply, tools_used=list(dict.fromkeys(used)), actions=actions, source="ai")
    db.add(msg)
    db.commit()
    return msg
