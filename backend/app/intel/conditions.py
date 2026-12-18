"""Market condition detector: what kind of market each pair is in, in plain words.

Built only from the multi-timeframe analysis (app/analysis/service.py) on complete candles. No AI, no guessing:
every label comes from a fixed rule on numbers that are shown with it.

Labels
- trending_up / trending_down: the 1-hour trend is clear (trend strength ADX >= 25 and a direction).
- sideways: no real trend (ADX < 20).
- unclear: in between.
- high_volatility / low_volatility: candles are much bigger / smaller than usual (top 20% / bottom 25% of the
  last 100 hours).
- possible_breakout: sideways and the price is pressing against a level it stopped at before.
- possible_reversal: the trend's last swing point was broken the other way, or the price moved very far very fast.
- unusual_move: the last 1-hour candle was at least 2.5 times a normal candle, or the last 5 hours moved at least
  4 normal candles in one direction.
"""
from app.intel.plain import ccy, pair, pair_words

LABEL_TEXT = {
    "trending_up": "Trending up",
    "trending_down": "Trending down",
    "sideways": "Moving sideways",
    "unclear": "No clear direction",
    "high_volatility": "Very jumpy",
    "low_volatility": "Very quiet",
    "possible_breakout": "Possible breakout",
    "possible_reversal": "Possible turn",
    "unusual_move": "Unusual move",
    "no_data": "Not enough data",
}

MEANING = {
    "trending_up": "Buyers are in control: the price keeps making higher highs. Trend strategies usually like this.",
    "trending_down": "Sellers are in control: the price keeps making lower lows. Trend strategies usually like this.",
    "sideways": "The price is going back and forth without a clear direction. Trend strategies often lose here.",
    "unclear": "There is a weak direction at best. Signals are less reliable than in a clear trend.",
    "high_volatility": "Prices are moving much more than usual, so stops get hit more easily and surprises are more likely.",
    "low_volatility": "Prices are barely moving, so trading costs eat a bigger share of any gain.",
    "possible_breakout": "The price is pushing against a level it stopped at before. If it breaks through, a new move can "
                         "start, but many breakouts fail and come back.",
    "possible_reversal": "The move may be running out of steam or turning. This is a warning sign, not a prediction.",
    "unusual_move": "Something moved the price a lot more than normal. Often news is behind it; check before trading.",
}


def classify(instrument: str, analysis: dict) -> dict:
    """Condition labels and plain sentences for one pair, from analyse_instrument() output."""
    h1 = (analysis.get("timeframes") or {}).get("H1") or {}
    d1 = (analysis.get("timeframes") or {}).get("D") or {}
    if not h1.get("ok"):
        return {"instrument": instrument, "labels": ["no_data"], "primary": "no_data",
                "label_text": LABEL_TEXT["no_data"], "headline": f"Not enough clean price data for {pair(instrument)} yet.",
                "details": [], "evidence": {}, "source": "none", "as_of": None}
    base, quote = instrument.split("_")
    reg = h1.get("regime") or {}
    adx, direction = reg.get("adx"), reg.get("direction")
    vol = h1.get("volatility") or {}
    vpct = vol.get("percentile")
    labels = []
    if reg.get("regime") == "trending" and direction == "up":
        labels.append("trending_up")
    elif reg.get("regime") == "trending" and direction == "down":
        labels.append("trending_down")
    elif reg.get("regime") == "ranging":
        labels.append("sideways")
    else:
        labels.append("unclear")
    primary = labels[0]
    if vpct is not None and vpct > 80:
        labels.append("high_volatility")
    elif vpct is not None and vpct < 25:
        labels.append("low_volatility")

    atr = h1.get("atr") or 0
    price = h1.get("close")
    near = None
    if primary in ("sideways", "unclear") and price and atr:
        for side in ("resistance", "support"):
            z = h1.get(side)
            if z and abs(price - z["mid"]) <= 0.5 * atr:
                near = side
        if h1.get("inside_zone"):
            near = near or "level"
        if near:
            labels.append("possible_breakout")
    bos = h1.get("break_of_structure")
    rsi = h1.get("rsi")
    stretched = rsi is not None and ((primary == "trending_up" and rsi >= 75) or (primary == "trending_down" and rsi <= 25))
    against = (primary == "trending_up" and bos == "bearish") or (primary == "trending_down" and bos == "bullish")
    if stretched or against:
        labels.append("possible_reversal")
    lr, m5 = h1.get("last_range_atr"), h1.get("move_5_atr")
    if (lr is not None and lr >= 2.5) or (m5 is not None and abs(m5) >= 4):
        labels.append("unusual_move")

    strong, weak = (base, quote) if direction == "up" else (quote, base)
    headline = {
        "trending_up": f"The {ccy(base)} is getting stronger against the {ccy(quote)}. Buyers keep pushing {pair(instrument)} up.",
        "trending_down": f"The {ccy(base)} is getting weaker against the {ccy(quote)}. Sellers keep pushing {pair(instrument)} down.",
        "sideways": f"{pair(instrument)} is moving sideways: neither the {ccy(base)} nor the {ccy(quote)} is winning right now.",
        "unclear": f"{pair(instrument)} has no clear direction at the moment.",
    }[primary]
    details = []
    if primary in ("trending_up", "trending_down"):
        details.append(f"The trend looks fairly strong (trend strength {adx}; above 25 means a clear trend). "
                       f"The {ccy(strong)} is the stronger side.")
    elif primary == "sideways":
        details.append(f"Trend strength is low ({adx}; below 20 means no real trend).")
    if "high_volatility" in labels:
        details.append(f"It's jumpier than usual: a normal hour now moves about {h1.get('atr_pips')} pips, more than "
                       f"in {vpct}% of the last 100 hours. Stops get hit more easily.")
    elif "low_volatility" in labels:
        details.append(f"It's very quiet: a normal hour moves only about {h1.get('atr_pips')} pips. Costs eat more of any gain.")
    if "possible_breakout" in labels:
        details.append(f"The price is pressing on a {'ceiling' if near == 'resistance' else 'floor' if near == 'support' else 'level'} "
                       "it stopped at before. A break could start a move, but many breakouts fail.")
    if "possible_reversal" in labels:
        details.append("The move may be tiring: " + ("it rose very fast recently." if stretched and primary == "trending_up"
                       else "it fell very fast recently." if stretched else "the last turning point was broken the other way.")
                       + " That's a warning sign, not a prediction.")
    if "unusual_move" in labels:
        details.append("The latest move is much bigger than normal. News is often behind moves like this; "
                       "I can't confirm the cause from price data alone.")
    dbias = d1.get("bias") if d1.get("ok") else None
    if dbias and primary in ("trending_up", "trending_down"):
        agree = (dbias == "bullish" and primary == "trending_up") or (dbias == "bearish" and primary == "trending_down")
        details.append("The daily chart points the same way." if agree else
                       "The daily chart doesn't agree yet, so this could be a short move inside a bigger picture.")
    data = h1.get("data") or {}
    return {"instrument": instrument, "name": pair_words(instrument), "labels": labels, "primary": primary,
            "label_text": LABEL_TEXT[primary], "headline": headline, "details": details,
            "meanings": {lb: MEANING[lb] for lb in labels if lb in MEANING},
            "evidence": {"trend_strength_adx": adx, "direction": direction, "normal_hour_pips": h1.get("atr_pips"),
                         "volatility_percentile": vpct, "rsi": rsi, "last_candle_vs_normal": lr,
                         "last_5_hours_vs_normal": m5, "daily_bias": dbias},
            "source": "live" if data.get("live") else "historical", "as_of": h1.get("last_time")}
