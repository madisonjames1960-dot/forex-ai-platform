"""Plain-language explainers built only from platform data (no AI, so they always work and never invent).

- explain_trade(): why the system wants a trade, what supports it, what could go wrong, and what's at risk.
  Built right before an order is sent and saved with the decision.
- review_trade(): what happened after a trade closed and what can (and can't) be learned from it.
- explain_risk(): what a risk setting means in dollars for this account.
- explain_event(): what an economic release is and why it can move a currency.
"""
from datetime import datetime

from app.intel.plain import SOURCES, ccy, money, pair, source_of_broker
from app.market_data.instruments import pip_size
from app.risk.engine import usd

# What each built-in strategy is looking for, in plain words. {up}/{down} are filled with the trade's direction.
WHY = {
    "trend_following": ("The price has been moving {dir} for a while. It just pulled back a little and then started "
                        "moving {dir} again. This strategy joins an existing trend after a small dip."),
    "breakout": ("The price just closed {beyond} the {extreme} level of the last several hours, and the trend is "
                 "getting stronger. This strategy bets that a break like this keeps going."),
    "momentum": ("The price has started to speed up {dir}, and several measures of momentum agree. This strategy tries "
                 "to catch the start of a push."),
    "mean_reversion": ("The market has been moving sideways, and the price just stretched unusually far {away}. This "
                       "strategy bets it snaps back toward the middle of its recent range."),
    "price_action": ("A strong candle just formed at a price level where the market turned before, in the direction "
                     "of the wider trend. This strategy reads that as buyers (or sellers) stepping in."),
    "market_structure": ("The market has been making {steps}. The price just broke past its last turning point, "
                         "which this strategy reads as the trend continuing."),
    "london_breakout": ("During the quiet Asian hours the price stayed in a small box. London has opened and the price "
                        "broke {beyond} that box. This strategy bets the break carries on during the London session."),
}

FAIL_GENERIC = {
    "trend_following": "Trends end. If this dip is the start of a turn, the trade loses.",
    "breakout": "Many breakouts fail: the price pokes through and then comes back.",
    "momentum": "Momentum often fades quickly, especially if the bigger trend points the other way.",
    "mean_reversion": "Sometimes a stretched price keeps stretching, for example when news starts a new trend.",
    "price_action": "Candle patterns are noisy; many of them lead nowhere.",
    "market_structure": "A break of the last turning point can be a fake-out that quickly reverses.",
    "london_breakout": "If London's first move is a fake-out, the price can swing back through the box.",
}


def _dirs(direction: int) -> dict:
    up = direction == 1
    return {"dir": "up" if up else "down", "beyond": "above" if up else "below", "extreme": "highest" if up else "lowest",
            "away": "down" if up else "up", "steps": "higher highs and higher lows (rising steps)" if up
            else "lower highs and lower lows (falling steps)"}


def explain_trade(*, strategy: str, strategy_name: str, instrument: str, direction: int, price: float | None,
                  stop: float, target: float | None, units: int, risk_usd: float, equity: float | None,
                  signal_reason: str, source: str, market: dict | None = None, analysis: dict | None = None,
                  events: list[dict] | None = None, tested: dict | None = None, news_known: bool = True) -> dict:
    """The full explanation shown before (and after) a trade. Every number comes from the arguments."""
    action = "BUY" if direction == 1 else "SELL"
    base, quote = instrument.split("_")
    pip = pip_size(instrument)
    stop_pips = round(abs((price or stop) - stop) / pip, 1) if price else None
    tgt_pips = round(abs(target - price) / pip, 1) if price and target is not None else None
    why = WHY.get(strategy, "").format(**_dirs(direction)) if strategy in WHY else \
        f"Your learned method's rules matched: {signal_reason}"
    meaning = (f"Buying {pair(instrument)} means betting the {ccy(base)} gets stronger against the {ccy(quote)}."
               if direction == 1 else
               f"Selling {pair(instrument)} means betting the {ccy(base)} gets weaker against the {ccy(quote)}.")
    supports, against = [], []
    if market and market.get("primary") not in (None, "no_data"):
        prim = market["primary"]
        if (prim == "trending_up" and direction == 1) or (prim == "trending_down" and direction == -1):
            supports.append("The 1-hour trend points the same way as this trade.")
        elif prim in ("trending_up", "trending_down"):
            against.append("The 1-hour trend points the other way.")
        if "high_volatility" in market.get("labels", []):
            against.append("The market is jumpier than usual, so the stop is easier to hit.")
        if "unusual_move" in market.get("labels", []):
            against.append("There was an unusually big move just now; the cause isn't confirmed.")
        if "possible_reversal" in market.get("labels", []):
            against.append("There are signs the current move may be tiring.")
    if analysis:
        al = analysis.get("alignment", "")
        want = "bullish" if direction == 1 else "bearish"
        if al in (f"aligned_{want}", f"higher_tf_{want}"):
            supports.append("The daily and 4-hour charts lean the same way.")
        elif al.endswith("bullish" if direction == -1 else "bearish"):
            against.append("The daily and 4-hour charts lean the other way.")
        elif al == "mixed":
            against.append("The 1-hour, 4-hour and daily charts disagree, so the direction is uncertain.")
    soon = [e for e in (events or []) if e.get("impact") == "high" and 0 <= e.get("minutes_away", -1) <= 24 * 60
            and e.get("currency") in (base, quote)]
    for e in soon[:3]:
        hrs = e["minutes_away"] / 60
        when = f"in about {round(hrs)} hours" if hrs >= 1.5 else f"in about {e['minutes_away']} minutes"
        against.append(f"Important {e['currency']} news is due {when} ({e['title']}). It could move the price sharply either way.")
    if not news_known:
        against.append("The economic calendar couldn't be read recently, so upcoming news is unknown.")
    if strategy in FAIL_GENERIC:
        against.append(FAIL_GENERIC[strategy])
    if tested and tested.get("trades"):
        t = tested
        if t["trades"] < 100:
            against.append(f"The Lab test behind this strategy had only {t['trades']} trades on unseen prices, which is "
                           "too few to be sure it really works.")
    else:
        against.append("There is no Lab test result on unseen prices behind this signal.")
    if not supports:
        supports.append("Only the strategy's own rule; nothing else in the data clearly backs it up.")

    pct = (risk_usd / equity * 100) if equity else None
    risk_line = (f"If the stop loss is hit, you could lose about {money(risk_usd)}"
                 + (f", which is {pct:.2f}% of your account" if pct is not None else "")
                 + ". It can be a bit more if the price jumps past the stop (for example over a weekend or on news).")
    evidence = None
    if tested and tested.get("trades"):
        evidence = (f"In the Lab test on prices it hadn't seen, this strategy won {tested.get('win_rate')}% of "
                    f"{tested['trades']} trades, averaging {tested.get('expectancy_r', 0):+.2f}R per trade "
                    f"(R = the amount risked). That's a simulation on past prices, not a promise.")
    return {
        "headline": f"Forex AI is considering {'buying' if direction == 1 else 'selling'} {pair(instrument)}.",
        "pair": pair(instrument), "action": action, "meaning": meaning,
        "price": price, "price_source": SOURCES["live"],
        "why": why, "strategy": strategy_name, "rule_text": signal_reason,
        "supports": supports, "could_fail": against,
        "entry": price, "stop": stop, "target": target, "stop_pips": stop_pips, "target_pips": tgt_pips,
        "units": units, "risk_usd": round(risk_usd, 2), "risk_pct": None if pct is None else round(pct, 2),
        "risk_text": risk_line,
        "news": [{"title": e["title"], "currency": e["currency"], "time": e.get("time"), "minutes_away": e.get("minutes_away")}
                 for e in soon],
        "news_text": ("No important news for these currencies in the next 24 hours." if news_known and not soon
                      else "Upcoming news listed above." if soon else "News risk unknown (calendar not read recently)."),
        "confidence": None,
        "confidence_text": ("No confidence score is shown: there aren't enough real or practice trades yet to measure "
                            "how often signals like this actually work."),
        "evidence": evidence, "account_source": SOURCES.get(source, source),
        "disclaimer": "This is a possible opportunity, not a guaranteed profit.",
    }


def _exit_words(reason: str | None) -> str:
    r = (reason or "").lower()
    if r.startswith("stop"):
        return "it hit its stop loss (the automatic exit that caps the loss)"
    if r.startswith("target"):
        return "it reached its take-profit target"
    if r.startswith("time"):
        return "it ran out of time (this strategy closes trades after a set number of hours)"
    if "emergency" in r:
        return "the emergency stop closed it"
    if "loss limit" in r:
        return "a loss limit was passed, so all trades were closed"
    if "manual" in r:
        return "it was closed by hand"
    return f"it closed ({reason or 'reason not recorded'})"


def review_trade(pos: dict, proposal: dict | None, trades_so_far: int) -> dict:
    """pos: a closed Position as a dict (from trading routes _pos). proposal: the decision's saved proposal."""
    proposal = proposal or {}
    d = pos["direction"]
    inst = pos["instrument"]
    pip = pip_size(inst)
    won = (pos.get("pnl_usd") or 0) > 0
    r = pos.get("r")
    expected = "rise" if d == 1 else "fall"
    stop_pips = abs(pos["entry_price"] - pos["stop"]) / pip
    mfe, mae = pos.get("mfe_pips") or 0, pos.get("mae_pips") or 0
    happened = []
    if mfe or mae:
        if mfe >= stop_pips * 0.5 and not won:
            happened.append(f"The price first went the right way (up to {mfe:g} pips in profit), then turned around.")
        elif mae >= stop_pips * 0.8 and won:
            happened.append(f"It came close to the stop (about {mae:g} pips against you) before turning in your favour.")
        elif not won:
            happened.append(f"The price mostly moved against the trade (at most {mfe:g} pips in profit, {mae:g} pips against).")
        else:
            happened.append(f"The price moved the expected way (up to {mfe:g} pips in profit).")
    exit_text = _exit_words(pos.get("exit_reason"))
    slip = None
    entry_ref = proposal.get("entry_ref")
    if entry_ref:
        diff = (pos["entry_price"] - entry_ref) * d / pip  # positive = paid more than planned
        slip = round(diff, 1)
    exec_text = (None if slip is None else
                 "The entry price matched the plan." if abs(slip) < 0.5 else
                 f"The entry filled {abs(slip):g} pips {'worse' if slip > 0 else 'better'} than the price at the moment of the decision.")
    src = source_of_broker(pos.get("broker"))
    head = (f"Your {pair(inst)} {'buy' if d == 1 else 'sell'} closed with a "
            f"{'profit' if won else 'loss'} of {money(abs(pos.get('pnl_usd') or 0))}"
            + (f" ({r:+.2f}R, where 1R is the amount risked)" if r is not None else "") + ".")
    if won:
        lesson = ("One winning trade doesn't prove the strategy works, just as one loss wouldn't prove it doesn't. "
                  "What matters is how it does over many trades.")
    else:
        lesson = ("The trade's idea didn't work this time. That's normal: every strategy has losing trades. "
                  "This one loss doesn't mean the strategy is bad; we need many trades to judge it.")
    if trades_so_far < 10:
        lesson += f" So far there {'is' if trades_so_far == 1 else 'are'} only {trades_so_far} closed trade{'s' if trades_so_far != 1 else ''} for it here."
    return {"headline": head,
            "why_entered": (WHY.get(pos["strategy"], "").format(**_dirs(d)) if pos["strategy"] in WHY
                            else f"Its rules matched: {pos.get('reason')}"),
            "expected": f"The system expected {pair(inst)} to {expected}.",
            "what_happened": " ".join(happened) or "Detailed price path wasn't recorded for this trade.",
            "why_closed": f"It closed because {exit_text}.",
            "execution": exec_text, "lesson": lesson, "source_text": SOURCES[src],
            "costs": (f"Trading costs (spread and slippage) were about {money(pos.get('cost_usd'))}."
                      if pos.get("cost_usd") else None)}


def explain_risk(*, equity: float, risk_pct: float, daily_pct: float, weekly_pct: float, drawdown_pct: float,
                 max_open: int, leverage: float, stop_pips: float = 20.0, instrument: str = "EUR_USD",
                 price: float | None = None, source: str = "paper") -> dict:
    """What these risk settings mean in dollars for this account. Pure maths, explained."""
    pip = pip_size(instrument)
    price = price or (150.0 if instrument.endswith("JPY") else 1.10 if instrument.startswith("EUR") else 1.0)
    risk = equity * risk_pct / 100
    per_unit = usd(instrument, stop_pips * pip, price)
    units = int(risk / per_unit) if per_unit > 0 else 0
    notional = units * price if instrument.endswith("_USD") else float(units)
    margin = notional / leverage if leverage else None
    eff_lev = notional / equity if equity else None
    day, week, dd = equity * daily_pct / 100, equity * weekly_pct / 100, equity * drawdown_pct / 100
    pip_value = usd(instrument, pip, price) * units
    lines = [
        {"name": "Risk per trade", "text": f"You're putting {money(risk)} of your {money(equity)} account at risk on each trade "
                                           f"({risk_pct:g}%). If the stop loss is reached, you could lose about {money(risk)}, "
                                           "plus a little more if the price jumps past the stop."},
        {"name": "Position size", "text": f"With a {stop_pips:g}-pip stop on {pair(instrument)}, that means about {units:,} units. "
                                          f"Each pip is then worth about {money(pip_value)}."},
        {"name": "Leverage", "text": f"That trade controls about {money(notional)} of currency with your {money(equity)}: "
                                     f"about {eff_lev:.1f} times your money. Leverage means borrowing to control more than you "
                                     "have; it makes both wins and losses bigger." if eff_lev else "Leverage can't be worked out without an account balance."},
        {"name": "Margin", "text": (f"The broker would hold about {money(margin)} of your money as a deposit while it's open "
                                    f"(at the {leverage:g}:1 maximum you set).") if margin is not None else ""},
        {"name": "Stop loss", "text": f"The stop loss closes the trade automatically {stop_pips:g} pips away, so one trade can't lose much more than {money(risk)}."},
        {"name": "Take profit", "text": "The take profit closes the trade when it reaches its target. Each strategy sets its "
                                        "own target, at least as far away as the stop."},
        {"name": "Daily loss limit", "text": f"If you're down {money(day)} in one trading day ({daily_pct:g}%), no new trades open. "
                                             f"A new trade also only opens if all open trades hitting their stops together "
                                             f"would still stay inside that {money(day)}. If a price jump still pushes the loss past it, "
                                             "every trade is closed."},
        {"name": "Weekly loss limit", "text": f"The same for the week: {money(week)} ({weekly_pct:g}%)."},
        {"name": "Maximum drawdown", "text": f"If the account falls {money(dd)} ({drawdown_pct:g}%) below its highest point, "
                                             "trading stops and open trades are closed."},
        {"name": "Open trades", "text": f"At most {max_open} trades at once. In a bad moment they can all lose together: "
                                        f"about {money(risk * max_open)} if every stop is hit."},
    ]
    return {"equity": round(equity, 2), "source_text": SOURCES.get(source, source), "units": units,
            "risk_usd": round(risk, 2), "lines": [ln for ln in lines if ln["text"]],
            "note": "Example numbers use a typical stop distance; each real trade uses its own stop."}


# What common releases are, why they matter, and how surprises tend to be read. Matched by words in the title.
EVENTS = [
    (("cpi", "inflation", "pce", "price index"),
     "Inflation figures: how fast prices are rising in that country.",
     "Higher inflation can push the central bank to keep interest rates high or raise them, which often supports the currency."),
    (("rate decision", "interest rate", "cash rate", "funds rate", "bank rate", "monetary policy", "rate statement", "official bank rate"),
     "A central bank decides its interest rate (the cost of borrowing in that currency).",
     "Higher rates usually make a currency more attractive to hold. What the bank says about the future often moves the price more than the decision itself."),
    (("non-farm", "nonfarm", "employment change", "unemployment", "jobless", "payroll", "claimant", "jolts"),
     "Jobs figures: how many people found work, or are out of work.",
     "Strong job numbers suggest a healthy economy, which can lead to higher interest rates and a stronger currency."),
    (("gdp",), "GDP: how much the whole economy grew.",
     "Faster growth tends to support the currency; a shrinking economy tends to weigh on it."),
    (("retail sales",), "Retail sales: how much people spent in shops.",
     "Shoppers spending more points to a stronger economy."),
    (("pmi", "ism"), "A survey of businesses (PMI): above 50 means business is growing, below 50 shrinking.",
     "Surveys come out early, so they can hint at where the economy is heading."),
    (("speaks", "speech", "testifies", "press conference", "minutes", "statement", "testimony"),
     "A central bank official speaks, or the bank publishes notes from its meeting.",
     "Hints about future interest rates can move the currency, even with no new numbers."),
    (("trade balance",), "Trade balance: what the country sells abroad minus what it buys.", "Usually a smaller market mover."),
]


def explain_event(ev: dict) -> dict:
    t = (ev.get("title") or "").lower()
    what, why = "An economic release or event for this currency.", "Big surprises in any release can move the currency."
    for keys, w, y in EVENTS:
        if any(k in t for k in keys):
            what, why = w, y
            break
    fc, prev, act = ev.get("forecast"), ev.get("previous"), ev.get("actual")
    expect = (f"The market expects {fc}" + (f" (last time: {prev})." if prev else ".")) if fc else \
        (f"No forecast given. Last time it was {prev}." if prev else "No forecast or previous number given by the calendar.")
    if act:
        actual = f"Announced: {act}."
    elif ev.get("minutes_away", 1) < 0:
        actual = "The actual result isn't available from the free calendar this app uses, so I can't tell you how it compared."
    else:
        actual = "Not announced yet."
    how = ("What moves prices is the surprise: the gap between what was expected and what came out. If the market "
           "already expected good news, good news may barely move the price, and slightly less good news can even "
           "push the currency down.")
    caution = ("This is high-impact news: prices can jump in the minutes around it, and the app won't open new trades "
               "30 minutes either side." if ev.get("impact") == "high" else
               "Medium impact: it can move the price, usually less than high-impact news." if ev.get("impact") == "medium"
               else "Usually small effect on prices.")
    return {"what": what, "currency": ev.get("currency"), "currency_name": ccy(ev.get("currency") or ""),
            "why_it_matters": why, "expected": expect, "actual": actual, "how_to_read": how, "caution": caution}


def minutes_text(minutes: int) -> str:
    if minutes < 0:
        return "already out"
    if minutes < 90:
        return f"in {minutes} minutes"
    if minutes < 48 * 60:
        return f"in about {round(minutes / 60)} hours"
    return f"in about {round(minutes / 1440)} days"


def day_key(now: datetime) -> str:
    from app.trading.state import day_start
    return day_start(now).strftime("%Y-%m-%d")
