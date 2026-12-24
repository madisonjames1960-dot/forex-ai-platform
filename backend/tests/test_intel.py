"""The intelligence and learning layer: market conditions, currency strength, strategy health, trade explanations
and reviews, risk and event explainers, the daily briefing and the tutor. Checks accuracy of the numbers, honesty
(no invented facts, sources kept apart), plain language, data-source failures, and that none of it can trade."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.ai import llm
from app.ai.llm import LLMResponse
from app.calendar import service as calendar
from app.db.models import Briefing, Decision, EconomicEvent, Position, StrategyDeployment
from app.intel import briefing, health
from app.intel.conditions import classify
from app.intel.explain import FAIL_GENERIC, WHY, explain_event, explain_risk, explain_trade, review_trade
from app.intel.market import strength_from_changes, strength_sentence
from app.intel.plain import lookup, source_of_broker
from app.intel.style import JARGON, MENTOR_STYLE
from app.market_data import service as market
from app.trading.cycle import run_cycle
from tests.test_ai import FakeLLM
from tests.test_trading import NOW, db, fake, promising_run, start_paper  # noqa: F401


@pytest.fixture(autouse=True)
def no_llm():
    from app.analysis.service import clear_cache
    clear_cache()  # analysis is cached for 60 s across requests; tests must not see another test's prices
    llm.set_client(None)
    yield
    llm.set_client(None)


def tf(**kw):
    base = {"ok": True, "close": 1.1, "atr": 0.0010, "atr_pips": 10.0, "rsi": 55.0, "regime": {"regime": "trending", "adx": 31.0, "direction": "up"},
            "volatility": {"state": "normal", "percentile": 50}, "support": None, "resistance": None, "inside_zone": None,
            "break_of_structure": None, "last_range_atr": 1.0, "move_5_atr": 1.0, "bias": "bullish",
            "last_time": "2026-12-16T13:00:00+00:00", "data": {"live": True}}
    base.update(kw)
    return base


def analysis(h1=None, d=None):
    return {"timeframes": {"H1": h1 or tf(), "H4": tf(), "D": d or tf()}, "alignment": "aligned_bullish"}


def no_jargon(text: str):
    low = text.lower()
    for w in JARGON:
        assert f" {w} " not in f" {low} ", f"jargon '{w}' in: {text}"


# ---------- market condition detector ----------

def test_trend_labels_and_plain_headline():
    c = classify("EUR_USD", analysis())
    assert c["primary"] == "trending_up" and c["label_text"] == "Trending up"
    assert "euro is getting stronger against the US dollar" in c["headline"]
    down = classify("EUR_USD", analysis(tf(regime={"regime": "trending", "adx": 30, "direction": "down"}, bias="bearish")))
    assert down["primary"] == "trending_down" and "weaker" in down["headline"]
    for x in (c, down):
        no_jargon(x["headline"])
        for d in x["details"]:
            no_jargon(d)


def test_sideways_breakout_volatility_reversal_unusual():
    side = classify("GBP_USD", analysis(tf(regime={"regime": "ranging", "adx": 15, "direction": None}, close=1.2995,
                                           resistance={"low": 1.2990, "high": 1.3004, "mid": 1.2997, "touches": 3},
                                           volatility={"state": "high", "percentile": 92})))
    assert side["primary"] == "sideways"
    assert {"possible_breakout", "high_volatility"} <= set(side["labels"])
    rev = classify("EUR_USD", analysis(tf(rsi=81.0)))
    assert "possible_reversal" in rev["labels"]
    odd = classify("EUR_USD", analysis(tf(last_range_atr=3.1)))
    assert "unusual_move" in odd["labels"] and any("can't confirm the cause" in d for d in odd["details"])
    quiet = classify("EUR_USD", analysis(tf(volatility={"state": "low", "percentile": 10})))
    assert "low_volatility" in quiet["labels"]


def test_no_data_is_said_plainly():
    c = classify("EUR_USD", {"timeframes": {"H1": {"ok": False}}, "alignment": "insufficient_data"})
    assert c["primary"] == "no_data" and "Not enough" in c["headline"]


def test_daily_chart_disagreement_is_mentioned():
    c = classify("EUR_USD", analysis(d=tf(bias="bearish")))
    assert any("daily chart doesn't agree" in d for d in c["details"])


# ---------- currency strength ----------

def test_currency_strength_maths():
    rows = strength_from_changes({"EUR_USD": 1.0, "USD_JPY": 1.0, "GBP_USD": 0.0, "AUD_USD": 0.0, "USD_CAD": 0.0,
                                  "USD_CHF": 0.0, "NZD_USD": 0.0})
    by = {r["currency"]: r for r in rows}
    # vs USD: EUR +1, JPY -1, others 0, USD 0 -> average 0
    assert by["EUR"]["score"] == pytest.approx(1.0) and by["JPY"]["score"] == pytest.approx(-1.0)
    assert rows[0]["currency"] == "EUR" and rows[-1]["currency"] == "JPY" and rows[0]["rank"] == 1
    assert "euro is the strongest" in strength_sentence(rows, "today")
    assert strength_from_changes({"EUR_USD": None}) == []
    flat = strength_from_changes({"EUR_USD": 0.01, "USD_JPY": 0.02, "GBP_USD": 0.0})
    assert "No currency stands out" in strength_sentence(flat, "today")


# ---------- strategy health ----------

def trades(rs, pnl_per_r=1.0):
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    return [{"r": r, "pnl_usd": r * pnl_per_r, "cost_usd": 0.05, "closed_at": t0 + timedelta(hours=i)} for i, r in enumerate(rs)]


TESTED = {"trades": 120, "win_rate": 45.0, "expectancy_r": 0.25, "profit_factor": 1.4}


def test_health_too_early_never_judges_few_trades():
    j = health.judge(trades([-1, -1, -1]), TESTED)
    assert j["status"] == "too_early" and "far too few" in j["summary"] and j["recommendation"] is None


def test_health_metrics_are_correct():
    m = health.metrics(trades([2, -1, -1, 2, -1]))
    assert m["trades"] == 5 and m["wins"] == 2 and m["losses"] == 3 and m["win_rate"] == 40.0
    assert m["avg_r"] == pytest.approx(0.2) and m["profit_factor"] == pytest.approx(4 / 3, abs=0.01)
    assert m["max_drawdown_r"] == pytest.approx(2.0) and m["max_losing_streak"] == 2 and m["current_losing_streak"] == 1
    assert m["costs_usd"] == pytest.approx(0.25) and m["total_usd"] == pytest.approx(1.0)


def test_health_behaving_as_tested():
    j = health.judge(trades([2, -1, -1, 2, -1, 2, -1, -1, 2, 1, -1, 2]), TESTED)
    assert j["status"] == "healthy" and "not proof" in j["summary"]


def test_health_flags_drift_and_recommends_without_changing_anything():
    j = health.judge(trades([-1] * 8 + [0.5, -1, -1, -1, 0.2, -1]), TESTED)
    assert j["status"] == "needs_review" and j["reasons"]
    assert "I won't change it or its risk myself" in j["recommendation"]
    assert "doesn't mean it's broken for good" in j["summary"]


def test_health_losing_overall_after_30_trades():
    rs = ([1.5, -1, -1] * 10)  # wins 1.5R once every 3: avg -0.17R
    j = health.judge(trades(rs), {**TESTED, "expectancy_r": -0.1, "win_rate": 34.0})
    assert j["status"] == "needs_review" and any("loses more than it makes" in r for r in j["reasons"])


def test_health_report_keeps_paper_practice_and_real_apart(client, auth, db, fake):
    start_paper(client, auth, db)
    now = NOW
    for i, broker in enumerate(["paper", "paper", "oanda_practice", "oanda_live"]):
        db.add(Position(client_order_id=f"h-{i}", strategy="always", version="1.0", instrument="EUR_USD", direction=1,
                        units=1000, entry_price=1.1, stop=1.098, target=1.104, risk_usd=2, entry_spread=0.0001, reason="t",
                        opened_at=now, checked_until=now, status="closed", closed_at=now + timedelta(hours=i),
                        exit_price=1.104, exit_reason="target", pnl_usd=4, r=2, simulated=broker == "paper", broker=broker))
    db.commit()
    rows = health.report(db)["strategies"]
    by = {r["source"]: r for r in rows}
    assert set(by) == {"paper", "practice", "real"}
    assert by["paper"]["metrics"]["trades"] == 2 and by["real"]["metrics"]["trades"] == 1
    assert "pretend" not in by["real"]["source_text"] and "real-money" in by["real"]["source_text"]
    assert source_of_broker("oanda_live") == "real" and source_of_broker("ctrader_practice") == "practice"


# ---------- trade explainer ----------

def test_trade_explanation_has_every_required_part():
    ev = [{"title": "CPI m/m", "currency": "USD", "impact": "high", "minutes_away": 120, "time": "x"}]
    ex = explain_trade(strategy="trend_following", strategy_name="Trend following", instrument="EUR_USD", direction=1,
                       price=1.1001, stop=1.0981, target=1.1041, units=500, risk_usd=1.0, equity=100.0,
                       signal_reason="EMA stack", source="paper", market=classify("EUR_USD", analysis()),
                       analysis=analysis(), events=ev, tested={"trades": 40, "win_rate": 48.0, "expectancy_r": 0.2})
    for k in ("pair", "action", "price", "why", "supports", "could_fail", "entry", "stop", "target", "risk_usd", "news",
              "confidence_text"):
        assert ex[k] not in (None, [], ""), k
    assert ex["action"] == "BUY" and ex["pair"] == "EUR/USD" and ex["stop_pips"] == pytest.approx(20.0)
    assert "about $1.00" in ex["risk_text"] and "1.00% of your account" in ex["risk_text"]
    assert any("USD news is due in about 2 hours" in a for a in ex["could_fail"])
    assert any("only 40 trades" in a for a in ex["could_fail"])
    assert ex["confidence"] is None and "No confidence score" in ex["confidence_text"]
    assert "not a guaranteed profit" in ex["disclaimer"]
    assert "betting the euro gets stronger" in ex["meaning"]
    no_jargon(ex["why"])


def test_trade_explanation_never_invents_news_or_evidence():
    ex = explain_trade(strategy="breakout", strategy_name="Breakout", instrument="USD_JPY", direction=-1, price=150.0,
                       stop=150.3, target=149.4, units=100, risk_usd=0.2, equity=None, signal_reason="x", source="real",
                       events=[], tested=None, news_known=False)
    assert ex["news"] == [] and "unknown" in ex["news_text"]
    assert any("no Lab test" in a for a in ex["could_fail"])
    assert ex["evidence"] is None and ex["account_source"] == "real-money trading"


def test_plain_reasons_for_every_strategy_have_no_jargon():
    for k, txt in WHY.items():
        no_jargon(txt.format(dir="up", beyond="above", extreme="highest", away="down", steps="rising steps"))
    for txt in FAIL_GENERIC.values():
        no_jargon(txt)


# ---------- trade review ----------

def pos(**kw):
    p = {"id": 1, "instrument": "EUR_USD", "direction": 1, "strategy": "trend_following", "reason": "x",
         "entry_price": 1.1002, "stop": 1.0982, "target": 1.1042, "pnl_usd": -1.0, "r": -1.0, "exit_reason": "stop",
         "mfe_pips": 12.0, "mae_pips": 20.5, "cost_usd": 0.07, "broker": "paper"}
    p.update(kw)
    return p


def test_review_of_a_losing_trade_explains_in_plain_words():
    r = review_trade(pos(), {"entry_ref": 1.1001}, 3)
    assert "loss of $1.00" in r["headline"] and "-1.00R" in r["headline"]
    assert "first went the right way" in r["what_happened"]
    assert "stop loss" in r["why_closed"]
    assert "This one loss doesn't mean the strategy is bad" in r["lesson"] and "only 3 closed trades" in r["lesson"]
    assert "1 pips worse" in r["execution"]
    assert r["source_text"].startswith("paper trading")


def test_review_of_a_winning_trade_doesnt_overclaim():
    r = review_trade(pos(pnl_usd=2.0, r=2.0, exit_reason="target", mfe_pips=40, mae_pips=3), {"entry_ref": 1.1002}, 25)
    assert "profit of $2.00" in r["headline"] and "doesn't prove the strategy works" in r["lesson"]
    assert r["execution"] == "The entry price matched the plan."


# ---------- risk explainer ----------

def test_risk_explainer_numbers():
    r = explain_risk(equity=100, risk_pct=2, daily_pct=4, weekly_pct=8, drawdown_pct=15, max_open=3, leverage=10,
                     stop_pips=20, instrument="EUR_USD", price=1.10)
    text = {ln["name"]: ln["text"] for ln in r["lines"]}
    assert "$2.00 of your $100.00 account" in text["Risk per trade"]
    assert r["units"] == 1000 and "about 1,000 units" in text["Position size"]
    assert "$4.00" in text["Daily loss limit"] and "$8.00" in text["Weekly loss limit"]
    assert "$15.00" in text["Maximum drawdown"] and "$6.00 if every stop is hit" in text["Open trades"]
    assert "borrowing" in text["Leverage"] and "$110.00" in text["Margin"] or "$11.00" in text["Margin"]


# ---------- economic events ----------

def test_event_explainer_considers_expectations_and_admits_missing_actuals():
    e = explain_event({"title": "CPI m/m", "currency": "USD", "impact": "high", "forecast": "0.3%", "previous": "0.2%",
                       "minutes_away": -30})
    assert "Inflation" in e["what"] and "0.3%" in e["expected"] and "0.2%" in e["expected"]
    assert "isn't available from the free calendar" in e["actual"]
    assert "surprise" in e["how_to_read"] and "good news may barely move" in e["how_to_read"]
    e2 = explain_event({"title": "Federal Funds Rate", "currency": "USD", "impact": "high", "minutes_away": 300})
    assert "central bank" in e2["what"] and e2["actual"] == "Not announced yet." and "No forecast" in e2["expected"]


def test_calendar_parser_keeps_forecast_and_previous():
    from app.calendar.provider import parse_ff
    evs, skipped = parse_ff([{"title": "CPI m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High",
                              "forecast": "0.3%", "previous": "0.2%"}])
    assert skipped == 0 and evs[0].forecast == "0.3%" and evs[0].previous == "0.2%" and evs[0].actual is None


# ---------- glossary ----------

def test_glossary_lookup():
    assert lookup("What is leverage?")["term"] == "leverage"
    assert lookup("pips")["term"] == "pip" and lookup("SL")["term"] == "stop loss"
    assert lookup("quantum flux") is None
    assert "borrowing" in lookup("leverage")["meaning"] and "$" in lookup("leverage")["example"]


# ---------- daily briefing ----------

@pytest.fixture
def cal_known(monkeypatch, db):
    monkeypatch.setattr(calendar, "configured", lambda: True)
    monkeypatch.setattr(calendar, "provider_name", lambda: "forexfactory")
    monkeypatch.setattr(calendar, "event_risk", lambda db, c, now: {"known": True, "blocking": [], "next": None})
    monkeypatch.setattr(calendar, "refresh", lambda *a, **k: {"refreshed": False})  # never call the real feed


def add_event(db, title, ccy, when, impact="high", forecast=None):
    db.add(EconomicEvent(provider="forexfactory", external_id=title + ccy, title=title, country=ccy, currency=ccy,
                         time=when, impact=impact, all_day=False, forecast=forecast))
    db.commit()


def test_briefing_without_ai_uses_only_platform_facts(client, auth, db, fake, cal_known):
    now = datetime.now(timezone.utc)
    add_event(db, "Non-Farm Employment Change", "USD", now + timedelta(hours=3), forecast="180K")
    b = briefing.get(db, now)
    assert b["written_by"] == "rules" and b["headline"]
    assert any("Non-Farm Employment Change" in c for c in b["confirmed"])
    assert any("Important news in the next few hours" in c for c in b["cautions"])
    assert b["view"].startswith("My view:") and "never certain" in b["note"]
    assert b["facts"]["events_24h"][0]["forecast"] == "180K"
    # cached for the day: same row, no second briefing
    assert briefing.get(db, now)["created_at"] == b["created_at"]
    assert len(db.scalars(select(Briefing)).all()) == 1


def test_briefing_with_ai_is_told_to_add_nothing_and_falls_back_on_bad_output(client, auth, db, fake, cal_known):
    now = datetime.now(timezone.utc)
    good = {"headline": "A calm day.", "confirmed": ["Nothing big moved."], "possible": [], "view": "Watch and wait."}
    fake_ai = FakeLLM([LLMResponse(json.dumps(good)), LLMResponse("not json at all")])
    llm.set_client(fake_ai)
    b = briefing.get(db, now)
    assert b["written_by"] == "ai" and b["headline"] == "A calm day." and b["view"].startswith("My view:")
    sent = fake_ai.calls[0]
    assert MENTOR_STYLE in sent["system"] and "Use ONLY the facts given" in sent["system"] and sent["json"] is True
    b2 = briefing.get(db, now + timedelta(hours=2), refresh=True)  # AI answer broken -> rule-based text
    assert b2["written_by"] == "rules" and b2["headline"] != "A calm day."


def test_briefing_refresh_is_limited_to_hourly(client, auth, db, fake, cal_known):
    now = datetime.now(timezone.utc)
    a = briefing.get(db, now)
    assert briefing.get(db, now + timedelta(minutes=10), refresh=True)["created_at"] == a["created_at"]


def test_briefing_when_prices_and_calendar_fail(client, auth, db, monkeypatch):
    market.set_adapter(None)  # no market data provider at all
    monkeypatch.setattr(calendar, "configured", lambda: False)
    b = briefing.get(db, datetime.now(timezone.utc))
    assert "can't read live prices" in b["headline"]
    assert any("calendar couldn't be read" in c for c in b["cautions"])
    assert any("Live prices aren't available" in c for c in b["cautions"])
    # written while prices were down: rebuilt by itself after 10 minutes, not stuck for the day
    later = briefing.get(db, datetime.fromisoformat(b["created_at"]) + timedelta(minutes=11))
    assert later["created_at"] != b["created_at"]


# ---------- endpoints: read-only, signed-in only, survive missing data ----------

def test_intel_endpoints_need_sign_in(client):
    for path in ("/api/intel/conditions", "/api/intel/briefing", "/api/intel/health", "/api/intel/glossary",
                 "/api/intel/calendar", "/api/intel/sources"):
        assert client.get(path).status_code == 401


def test_conditions_endpoint_survives_missing_prices(client, auth, db):
    market.set_adapter(None)
    r = client.get("/api/intel/conditions", headers=auth)
    assert r.status_code == 200
    assert all(p["primary"] == "no_data" for p in r.json()["pairs"]) and r.json()["strength"]["today"] == []


def test_risk_explain_changes_nothing(client, auth, db, fake):
    before = client.get("/api/risk/settings", headers=auth).json()["settings"]
    r = client.post("/api/intel/risk/explain", headers=auth, json={
        "risk_per_trade_pct": 2, "max_daily_loss_pct": 4, "max_weekly_loss_pct": 8, "max_drawdown_pct": 15,
        "max_open_positions": 3, "max_leverage": 10})
    assert r.status_code == 200 and "$200.00" in r.json()["lines"][0]["text"]  # 2% of the 10,000 paper account
    assert client.get("/api/risk/settings", headers=auth).json()["settings"] == before


def test_explanation_is_saved_before_the_order_and_review_after_close(client, auth, db, fake):
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    d = db.scalars(select(Decision)).one()
    p = db.scalars(select(Position)).one()
    ex = d.proposal["explain"]
    assert ex["action"] == "BUY" and ex["risk_usd"] == pytest.approx(d.proposal["risk_usd"])  # planned risk, before slippage
    assert d.proposal["market"]["primary"] in ("trending_up", "trending_down", "sideways", "unclear")
    got = client.get(f"/api/intel/decisions/{d.id}/explain", headers=auth).json()
    assert got["explain"]["pair"] == "EUR/USD" and got["outcome_text"] == "The trade was placed."
    assert client.get(f"/api/intel/positions/{p.id}/review", headers=auth).status_code == 409  # still open
    client.post(f"/api/trading/positions/{p.id}/close", headers=auth, json={"confirm": True})
    rv = client.get(f"/api/intel/positions/{p.id}/review", headers=auth).json()
    assert "closed by hand" in rv["why_closed"] and rv["source_text"].startswith("paper trading")


def test_explanation_failure_never_blocks_or_changes_a_trade(client, auth, db, fake, monkeypatch):
    import app.intel.explain as ex
    monkeypatch.setattr(ex, "explain_trade", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    assert db.scalars(select(Position)).one().status == "open"
    assert "explain" not in db.scalars(select(Decision)).one().proposal


# ---------- tutor ----------

def test_tutor_uses_the_mentor_style_and_has_only_read_tools():
    from app.ai import assistant, decision_agent, research
    assert assistant.SYSTEM.startswith(MENTOR_STYLE)
    assert "Answer the actual question first" in MENTOR_STYLE and "Never invent" in MENTOR_STYLE
    assert "Never add simulated and real results" in MENTOR_STYLE
    assert research.SUMMARY_SYSTEM.startswith(MENTOR_STYLE)
    assert "beginner" in decision_agent.SYSTEM
    names = {t["name"] for t in assistant.TOOLS}
    assert {"get_daily_briefing", "get_market_conditions", "get_strategy_health", "explain_trade_decision",
            "review_closed_trade", "explain_risk", "explain_term"} <= names
    writers = {n for n in names if not n.startswith(("get_", "explain_", "review_"))}
    # pause and emergency stop make things safer; the trade search and stop suggestion only propose (a person taps Approve)
    assert writers == {"pause_new_trades", "activate_emergency_stop", "find_trades_for_approval", "suggest_stop_change"}


def test_tutor_commands_work_without_ai(client, auth, db, fake, cal_known):
    from app.ai import assistant
    reply, _ = assistant.command(db, "/explain leverage", "owner@example.com")
    assert "borrowing" in reply and "Example:" in reply
    reply, _ = assistant.command(db, "/explain", "owner@example.com")
    assert "for example" in reply
    reply, _ = assistant.command(db, "/briefing", "owner@example.com")
    assert reply and "My view:" in reply


def test_tutor_tools_return_platform_data(client, auth, db, fake, cal_known):
    from app.ai import assistant
    start_paper(client, auth, db)
    run_cycle(db, NOW)
    d = db.scalars(select(Decision)).one()
    acts = []
    assert assistant.run_tool(db, "explain_trade_decision", {"decision_id": d.id}, "o", acts)["explain"]["action"] == "BUY"
    assert "strategies" in assistant.run_tool(db, "get_strategy_health", {}, "o", acts)
    assert assistant.run_tool(db, "explain_term", {"term": "pip"}, "o", acts)["term"] == "pip"
    risk = assistant.run_tool(db, "explain_risk", {"risk_per_trade_pct": 1}, "o", acts)
    assert "1%" in risk["lines"][0]["text"] and "$99." in risk["lines"][0]["text"]  # 1% of equity with a trade open
    acct = assistant.run_tool(db, "get_account", {}, "o", acts)
    assert acct["money"].startswith("paper trading")
    assert acts == []  # reading never performs an action
    dep = db.scalars(select(StrategyDeployment)).one()
    assert dep.enabled is True  # and never switches anything off


def test_health_flags_a_strategy_that_fires_far_less_than_tested(client, auth, db, fake):
    start_paper(client, auth, db)
    dep = db.scalar(select(StrategyDeployment))
    from app.db.models import BacktestRun
    run = db.scalar(select(BacktestRun))
    run.period_end = datetime.now(timezone.utc)
    run.summary = {"split_time": (run.period_end - timedelta(weeks=50)).isoformat(), "out_of_sample": {"trades": 100}}
    dep.created_at = datetime.now(timezone.utc) - timedelta(weeks=6)  # ~12 signals expected, none seen
    db.commit()
    act = health.report(db)["strategies"][0]["activity"]
    assert act["signals"] == 0 and act["expected"] >= 10 and act["flag"] == "too_quiet"
    assert "never loosened" in act["text"]
    for k in range(11):  # about as often as tested: no flag
        db.add(Decision(strategy="always", instrument="EUR_USD", bar_time=NOW + timedelta(hours=k), direction=1,
                        outcome="rejected", reason="x", proposal={}, checks=[{"name": "Spread", "passed": False, "detail": "wide"}]))
    db.commit()
    act = health.report(db)["strategies"][0]["activity"]
    assert act["flag"] is None and tuple(act["top_blockers"][0]) == ("Spread", 11)


def test_dashboard_screens_share_one_analysis_per_pair(monkeypatch):
    from app.analysis import service as svc
    svc.clear_cache()
    calls = []
    monkeypatch.setattr(svc, "analyse_instrument", lambda db, inst: calls.append(inst) or {"instrument": inst})
    assert svc.analyse_for_display(None, "EUR_USD") == {"instrument": "EUR_USD"}
    svc.analyse_for_display(None, "EUR_USD")
    svc.analyse_for_display(None, "GBP_USD")
    assert calls == ["EUR_USD", "GBP_USD"]
    svc.clear_cache()
    svc.analyse_for_display(None, "EUR_USD")
    assert calls == ["EUR_USD", "GBP_USD", "EUR_USD"]
