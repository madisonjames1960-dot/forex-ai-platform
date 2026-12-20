"""Each risk rule is tested on its own: a good trade passes, and breaking one rule rejects it with that reason."""
from dataclasses import replace

import pytest

from app.risk.engine import AccountState, Controls, Limits, MarketState, Proposal, Quote, evaluate

LIM = Limits(block_when_calendar_unknown=True)
CTL = Controls("paper", True, False)
MKT = MarketState(True, frozenset({"London"}), True)
ACCT = AccountState(10000, 10000, 10000, 0, 10000, 0, 10000)
Q = Quote(1.10000, 1.10010, False, True)
BUY = Proposal("EUR_USD", 1, 1.09810, 1.10410, "test")  # 20-pip stop, 40-pip target


def failed(res):
    return {c["name"] for c in res.failed}


def test_good_trade_approved_and_sized_by_engine():
    r = evaluate(BUY, Q, ACCT, LIM, CTL, MKT)
    assert r.approved, r.summary()
    assert r.entry == 1.10010  # buys at the ask
    # 0.5% of 10,000 = $50; stop 0.0020 per unit -> 25,000 units
    assert r.units in (24999, 25000) and r.risk_usd <= 50.0 + 1e-9  # rounded down, never over the limit


@pytest.mark.parametrize("change, rule", [
    (dict(ctl=Controls("paper", True, True)), "Emergency stop"),
    (dict(ctl=Controls("analysis_only", True, False)), "Mode"),
    (dict(ctl=Controls("paper", False, False)), "New trades"),
    (dict(mkt=MarketState(False, frozenset(), True)), "Market hours"),
    (dict(q=Quote(1.1, 1.1001, True, True)), "Live price"),
    (dict(q=None), "Live price"),
    (dict(q=Quote(1.1000, 1.1005, False, True)), "Spread"),
    (dict(mkt=MarketState(True, frozenset({"London"}), True, ("US CPI",))), "News"),
    (dict(mkt=MarketState(True, frozenset({"London"}), False)), "News"),
    (dict(mkt=MarketState(True, frozenset({"Sydney"}), True), lim=replace(LIM, allowed_sessions=("London",))), "Session"),
    (dict(acct=replace(ACCT, day_pnl=-100)), "Daily loss"),
    (dict(acct=replace(ACCT, week_pnl=-300)), "Weekly loss"),
    (dict(acct=replace(ACCT, equity=9150, peak_equity=10000)), "Drawdown"),
    (dict(acct=replace(ACCT, open_positions=(("GBP_USD", 1, 1), ("USD_JPY", 1, 1), ("AUD_USD", 1, 1)))), "Open positions"),
    (dict(acct=replace(ACCT, open_positions=(("EUR_USD", -1, 1),))), "One per pair"),
    (dict(acct=replace(ACCT, open_positions=(("GBP_USD", 1, 1), ("AUD_USD", 1, 1)))), "USD exposure"),
    (dict(p=replace(BUY, stop=1.10100)), "Stop side"),
    (dict(p=replace(BUY, stop=1.09990, target=1.10100)), "Stop distance"),
    (dict(p=replace(BUY, target=None)), "Target"),
    (dict(p=replace(BUY, target=1.10100)), "Reward:risk"),
])
def test_each_rule_rejects(change, rule):
    args = dict(p=BUY, q=Q, acct=ACCT, lim=LIM, ctl=CTL, mkt=MKT) | change
    r = evaluate(args["p"], args["q"], args["acct"], args["lim"], args["ctl"], args["mkt"])
    assert not r.approved and r.units == 0
    assert rule in failed(r), r.summary()


def test_calendar_unknown_allowed_only_by_setting():
    mkt = MarketState(True, frozenset({"London"}), False)
    assert evaluate(BUY, Q, ACCT, replace(LIM, block_when_calendar_unknown=False), CTL, mkt).approved


def test_sell_uses_bid_and_usd_jpy_sizing():
    q = Quote(150.000, 150.012, False, True)
    p = Proposal("USD_JPY", -1, 150.300, 149.400, "t")  # 30-pip stop from bid 150.000
    r = evaluate(p, q, ACCT, LIM, CTL, MKT)
    assert r.approved and r.entry == 150.000
    # $50 risk / (0.30 JPY per unit -> 0.30/150.3 USD) = 25,050 units
    assert r.units in (25049, 25050) and r.risk_usd <= 50.0 + 1e-9


def test_leverage_caps_size():
    tight = replace(BUY, stop=1.09960, target=1.10200)  # 5-pip stop -> 100,000 units wanted
    r = evaluate(tight, Q, ACCT, replace(LIM, max_leverage=5), CTL, MKT)
    assert r.approved and r.units * 1.1001 <= 50_000 + 1


def test_existing_exposure_reduces_free_margin():
    acct = replace(ACCT, open_positions=(("GBP_JPY", 1, 99_000),))
    r = evaluate(BUY, Q, acct, LIM, CTL, MKT)  # only $1,000 of the $100,000 margin left
    assert r.approved and r.units <= 1000 / 1.1001


def test_every_check_reported_even_when_approved():
    r = evaluate(BUY, Q, ACCT, LIM, CTL, MKT)
    names = {c["name"] for c in r.checks}
    assert {"Emergency stop", "Daily loss", "Drawdown", "Spread", "News", "Reward:risk", "Margin"} <= names


# ---------------- Pro upgrade A: crosses, metals and broker specs ----------------

def test_cross_pair_sizing_uses_the_usd_rate():
    from app.risk.engine import Quote as Q, Spec, evaluate
    # EUR/GBP at 0.8500, stop 30 pips; GBP worth $1.25. $50 budget / (0.0030 * 1.25) = 13,333 units
    p = Proposal("EUR_GBP", 1, 0.8470, 0.8560, "t")
    r = evaluate(p, Q(0.8499, 0.8500, False, True, 1.25), ACCT, LIM, CTL, MKT, Spec())
    assert r.approved, r.failed
    assert r.units == 13333 and abs(r.risk_usd - 50.0) < 0.01


def test_cross_without_usd_rate_is_blocked_not_guessed():
    from app.market_data import rates
    from app.risk.engine import Quote as Q, evaluate
    rates.clear()
    r = evaluate(Proposal("EUR_GBP", 1, 0.8470, 0.8560, "t"), Q(0.8499, 0.85, False, True, None), ACCT, LIM, CTL, MKT)
    assert not r.approved and any(c["name"] == "USD value" for c in r.failed)


def test_broker_minimum_rejects_instead_of_raising_risk():
    from app.risk.engine import Quote as Q, Spec, evaluate
    # Gold on MetaTrader: 1 lot = 100 oz, min 0.01 lot = 1 oz, step 1 oz. $50 risk, $80 stop -> 0.625 oz < 1 oz
    p = Proposal("XAU_USD", 1, 1920.0, 2200.0, "t")
    r = evaluate(p, Q(1999.8, 2000.0, False, True), ACCT, LIM, CTL, MKT, Spec(min_units=1, unit_step=1))
    assert not r.approved and "minimum" in next(c["detail"] for c in r.failed if c["name"] == "Size")
    # with a wider budget it rounds DOWN to the step
    p2 = Proposal("XAU_USD", 1, 1990.0, 2030.0, "t")
    r2 = evaluate(p2, Q(1999.8, 2000.0, False, True), ACCT, LIM, CTL, MKT, Spec(min_units=1, unit_step=1))
    assert r2.approved and r2.units == 5 and r2.risk_usd <= 50  # $50 / $10 per oz = 5 oz


def test_fractional_lot_steps_and_unavailable_instrument():
    from app.risk.engine import Quote as Q, Spec, evaluate
    p = Proposal("XAU_USD", 1, 1990.0, 2030.0, "t")
    r = evaluate(p, Q(1999.8, 2000.0, False, True), ACCT, LIM, CTL, MKT, Spec(min_units=0.01, unit_step=0.01))
    assert r.approved and r.units == 5 or r.units == 5.0
    r = evaluate(p, Q(1999.8, 2000.0, False, True), ACCT, LIM, CTL, MKT, Spec(available=False, note="Not offered."))
    assert not r.approved and any(c["name"] == "Instrument" for c in r.failed)


# ---------------- Phase B rules ----------------
# a wider daily limit so the "loss room" check (which also counts open trades' risk) doesn't hide the rule under test
LIM3 = replace(LIM, max_daily_loss_pct=3.0)

def test_total_open_risk_cap():
    # $160 already at risk to stops; this trade wants $50; cap 2% = $200 -> rejected, never shrunk to fit silently
    acct = replace(ACCT, open_risk_usd=160.0, open_positions=(("USD_JPY", 1, 1000, 160.0),))
    r = evaluate(BUY, Q, acct, LIM3, CTL, MKT)
    assert "Total open risk" in failed(r)
    assert evaluate(BUY, Q, replace(acct, open_risk_usd=140.0), LIM3, CTL, MKT).approved


def test_correlated_risk_counts_only_same_direction_on_shared_currency():
    # buy GBP_USD = short USD, same as buy EUR_USD -> correlated; $60 + $50 > 1% ($100)
    same = replace(ACCT, open_risk_usd=60.0, open_positions=(("GBP_USD", 1, 1000, 60.0),))
    r = evaluate(BUY, Q, same, LIM3, CTL, MKT)
    assert "Correlated risk" in failed(r) and "buy GBP/USD" in r.summary()
    # sell GBP_USD is long USD: it offsets, so it is not counted
    opposite = replace(same, open_positions=(("GBP_USD", -1, 1000, 60.0),))
    assert evaluate(BUY, Q, opposite, LIM3, CTL, MKT).approved
    # buy USD_JPY is long USD: not correlated with buy EUR_USD either
    other = replace(same, open_positions=(("USD_JPY", 1, 1000, 60.0),))
    assert evaluate(BUY, Q, other, LIM3, CTL, MKT).approved


def test_gold_and_usd_pairs_correlate_through_usd():
    from app.risk.engine import correlated
    assert correlated("EUR_USD", 1, (("XAU_USD", 1, 1, 10.0),))      # both short USD
    assert not correlated("EUR_USD", 1, (("XAU_USD", -1, 1, 10.0),))


def test_price_moved_since_signal():
    # signal at 1.09950, entry 1.10010 = 6 pips against a 20-pip stop -> 30% > 25%
    r = evaluate(replace(BUY, ref_price=1.09950), Q, ACCT, LIM, CTL, MKT)
    assert "Price moved since signal" in failed(r)
    assert evaluate(replace(BUY, ref_price=1.09990), Q, ACCT, LIM, CTL, MKT).approved   # 2 pips = 10%
    assert evaluate(replace(BUY, ref_price=1.10100), Q, ACCT, LIM, CTL, MKT).approved   # moved in our favour


def test_stop_must_respect_atr():
    # 20-pip stop with ATR 50 pips = 0.4 ATR < 0.5
    r = evaluate(replace(BUY, atr=0.0050), Q, ACCT, LIM, CTL, MKT)
    assert "Stop vs volatility" in failed(r)
    assert evaluate(replace(BUY, atr=0.0020), Q, ACCT, LIM, CTL, MKT).approved
    assert evaluate(replace(BUY, atr=0.0050), Q, ACCT, replace(LIM, min_stop_atr=0), CTL, MKT).approved  # 0 = off


def test_strategy_switch():
    r = evaluate(BUY, Q, ACCT, replace(LIM, disabled_strategies=("test",)), CTL, MKT)
    assert "Strategy switched on" in failed(r)
