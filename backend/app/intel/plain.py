"""Plain-language building blocks shared by every explainer.

Everything a beginner reads goes through here, so the wording stays simple and the same everywhere.
No AI: these are fixed texts, checked by tests.
"""

CURRENCY = {"USD": "US dollar", "EUR": "euro", "GBP": "British pound", "JPY": "Japanese yen",
            "AUD": "Australian dollar", "CAD": "Canadian dollar", "CHF": "Swiss franc", "NZD": "New Zealand dollar",
            "CNY": "Chinese yuan"}

# Where the numbers come from. Every explainer labels its numbers with one of these, and they are never mixed.
SOURCES = {
    "live": "live market data",
    "historical": "historical market data",
    "lab": "Lab test (a simulation on past prices)",
    "paper": "paper trading (simulated money, live prices)",
    "practice": "practice account (demo money at a real broker)",
    "real": "real-money trading",
    "ai": "AI interpretation (an opinion, not a fact)",
}


def ccy(code: str) -> str:
    return CURRENCY.get(code, code)


def pair_words(instrument: str) -> str:
    """'EUR_USD' -> 'the euro against the US dollar (EUR/USD)'."""
    base, quote = instrument.split("_")
    return f"the {ccy(base)} against the {ccy(quote)} ({base}/{quote})"


def pair(instrument: str) -> str:
    return instrument.replace("_", "/")


def source_of_broker(broker: str | None) -> str:
    """Position.broker -> one of 'paper', 'practice', 'real'."""
    if not broker or broker in ("paper", "signals"):  # signals are followed at live prices like paper trades
        return "paper"
    return "real" if broker.endswith("_live") else "practice"


def money(x: float | None) -> str:
    if x is None:
        return "unknown"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}"


# A small glossary for the tutor. Each entry: plain meaning, then a worked example with numbers.
GLOSSARY = {
    "pip": ("A pip is the smallest usual step a currency price moves. For most pairs it is the 4th number after "
            "the dot (0.0001). For yen pairs it is the 2nd (0.01).",
            "If EUR/USD goes from 1.1000 to 1.1025, it moved 25 pips. With 10,000 euros traded, each pip is worth "
            "about $1, so 25 pips is about $25."),
    "spread": ("The spread is the gap between the price you can buy at and the price you can sell at. It is the "
               "broker's fee, and you pay it on every trade.",
               "If EUR/USD shows 1.1000 to sell and 1.1001 to buy, the spread is 1 pip. You start every trade about "
               "1 pip down."),
    "leverage": ("Leverage means controlling a bigger trade than the money you have, a bit like borrowing to buy "
                 "more. It makes wins and losses bigger.",
                 "With $100 and 10:1 leverage you can open a $1,000 trade. If the price moves 1% against you, you lose "
                 "$10, which is 10% of your money, not 1%."),
    "margin": ("Margin is the part of your own money the broker holds as a deposit while a trade is open.",
               "A $1,000 trade at 20:1 leverage needs $50 of margin. That $50 is locked until the trade closes."),
    "stop loss": ("A stop loss is an order that closes your trade automatically if the price goes too far against "
                  "you. It puts a limit on how much one trade can lose.",
                  "You buy at 1.1000 with a stop at 1.0980. If the price falls to 1.0980, the trade closes, and you lose "
                  "those 20 pips and no more (unless the price jumps past the stop)."),
    "take profit": ("A take profit is an order that closes your trade automatically when it reaches your target, so "
                    "the gain is locked in.",
                    "You buy at 1.1000 with a target at 1.1040. If the price reaches 1.1040, the trade closes with a "
                    "40-pip gain."),
    "position size": ("Position size is how many units of a currency you trade. Bigger size means each pip is worth "
                      "more money.",
                      "10,000 units of EUR/USD: each pip is about $1. 1,000 units: each pip is about $0.10."),
    "risk per trade": ("Risk per trade is how much of your account you are willing to lose if one trade hits its "
                       "stop loss.",
                       "With $100 and 1% risk per trade, one losing trade costs about $1."),
    "drawdown": ("Drawdown is how far your account has fallen from its highest point.",
                 "Your account grew to $120, then fell to $108. That is a $12 drawdown, or 10%."),
    "win rate": ("Win rate is the share of trades that made money. On its own it says little: small wins and big "
                 "losses can lose money even with a high win rate.",
                 "Win 7 trades of $10 and lose 3 of $30: 70% win rate, but you made $70 and lost $90."),
    "profit factor": ("Profit factor is all the money won divided by all the money lost. Above 1 means more was won "
                      "than lost.",
                      "Won $150 in total, lost $100 in total: profit factor 1.5."),
    "expectancy": ("Expectancy is what one trade makes or loses on average over many trades. We often measure it in "
                   "R, where 1R is the amount you risk per trade.",
                   "If you risk $1 per trade and the expectancy is +0.2R, you make about 20 cents per trade on "
                   "average, over many trades. One or two trades can be very different."),
    "r multiple": ("R is the money you risked on a trade. A result of +2R means you made twice what you risked; -1R "
                   "means you lost what you risked.",
                   "Risk $1: a $2 gain is +2R, a $1 loss is -1R."),
    "trend": ("A trend is when the price keeps moving mostly one way over time, making higher highs (up) or lower "
              "lows (down).",
              "If EUR/USD went 1.0900, 1.0950, 1.0930, 1.1000, it is trending up: each dip stops higher than the last."),
    "range": ("A range (sideways market) is when the price moves back and forth between a floor and a ceiling "
              "without a clear direction.",
              "EUR/USD bouncing between 1.0950 and 1.1000 for days is a range."),
    "breakout": ("A breakout is when the price moves past a level it kept stopping at, which can start a new move. "
                 "Many breakouts fail and come back, so they are risky.",
                 "EUR/USD stopped at 1.1000 three times, then closed at 1.1015. That is a breakout above 1.1000."),
    "support": ("Support is a price level where the price has stopped falling before, because buyers stepped in.",
                "If EUR/USD bounced up from 1.0950 several times, 1.0950 is support."),
    "resistance": ("Resistance is a price level where the price has stopped rising before, because sellers stepped in.",
                   "If EUR/USD turned down at 1.1000 several times, 1.1000 is resistance."),
    "volatility": ("Volatility is how much and how fast the price moves. High volatility means bigger, faster moves, "
                   "which means bigger wins and losses and more surprises.",
                   "A pair that usually moves 10 pips an hour suddenly moving 40 pips an hour is highly volatile."),
    "atr": ("ATR (average true range) is the average size of a candle, in price, over recent bars. It is a simple "
            "way to measure volatility.",
            "If EUR/USD's 1-hour ATR is 12 pips, a normal hour moves about 12 pips from high to low."),
    "adx": ("ADX is a number from 0 to 100 that says how strong a trend is, not its direction. Below 20 means no "
            "real trend; above 25 means a clear trend.",
            "ADX 32 on EUR/USD: the price is trending clearly (up or down; other signs tell the direction)."),
    "rsi": ("RSI is a number from 0 to 100 that shows how fast the price has moved recently. Above 70 means it rose "
            "fast (stretched up); below 30 means it fell fast (stretched down).",
            "RSI 78 means the price climbed quickly. It can keep going, but a pause or dip is more likely than usual."),
    "backtest": ("A backtest runs a strategy on past prices to see how it would have done. It is a simulation, not "
                 "proof that it will work in the future.",
                 "A strategy that made +0.3R per trade on 2020 to 2024 prices may still lose in 2026."),
    "paper trading": ("Paper trading means the app trades with pretend money at live prices. Nothing real is bought "
                      "or sold.",
                      "A paper trade that 'made $5' made no real money; it shows how the strategy behaves live."),
    "slippage": ("Slippage is when your trade fills at a slightly worse price than expected, because the price moved "
                 "while the order was sent.",
                 "You wanted to buy at 1.1000 but got 1.1002: 2 pips of slippage."),
    "swap": ("Swap is a small fee (or sometimes a payment) for keeping a trade open overnight. It comes from the "
             "difference in interest rates between the two currencies.",
             "Holding a EUR/USD trade for 3 nights might cost a few cents per 10,000 units, depending on the broker."),
    "interest rate": ("A central bank's interest rate is the cost of borrowing money in that currency. Higher rates "
                      "often make a currency more attractive to hold, but markets react to surprises, not to the "
                      "news alone.",
                      "If everyone expected the US to raise rates and it does, the dollar may barely move. If it raises "
                      "rates when nobody expected it, the dollar often jumps."),
    "inflation": ("Inflation is how fast prices in a country are rising. High inflation can push a central bank to "
                  "raise interest rates.",
                  "US prices up 3% in a year: inflation is 3%."),
    "daily loss limit": ("The daily loss limit is the most the app lets your account lose in one trading day before "
                         "it stops opening trades (and closes them if the limit is passed).",
                         "$100 account with a 1% daily limit: once you are down $1 today, no new trades open."),
}

ALIASES = {"pips": "pip", "stop": "stop loss", "stoploss": "stop loss", "sl": "stop loss", "tp": "take profit",
           "target": "take profit", "lot": "position size", "lots": "position size", "size": "position size",
           "dd": "drawdown", "max drawdown": "drawdown", "pf": "profit factor", "r": "r multiple",
           "sideways": "range", "ranging": "range", "trending": "trend", "uptrend": "trend", "downtrend": "trend",
           "cpi": "inflation", "rates": "interest rate", "rate": "interest rate", "average true range": "atr",
           "relative strength index": "rsi", "demo": "paper trading", "simulation": "backtest",
           "backtesting": "backtest", "loss limit": "daily loss limit"}


def lookup(term: str) -> dict | None:
    t = term.strip().lower().rstrip("?").strip()
    for prefix in ("what is a ", "what is an ", "what is ", "what are ", "what does ", "explain "):
        if t.startswith(prefix):
            t = t[len(prefix):]
    t = t.removesuffix(" mean").strip()
    key = t if t in GLOSSARY else ALIASES.get(t)
    if key is None and t.endswith("s") and t[:-1] in GLOSSARY:
        key = t[:-1]
    if key is None:
        return None
    meaning, example = GLOSSARY[key]
    return {"term": key, "meaning": meaning, "example": example}
