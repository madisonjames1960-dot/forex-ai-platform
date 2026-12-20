"""Should the platform even look for trades on this pair right now? Pass / warn / fail checks.

This is analysis only. The independent risk engine (Phase 4) will enforce its own hard limits.
"""
from datetime import datetime

from app.market_data.sessions import session_status

# Typical OANDA practice spreads are well under these; above them, trading costs are too high.
from app.market_data.instruments import CATALOGUE as _CAT

MAX_SPREAD_PIPS = {k: v.max_spread_pips for k, v in _CAT.items()}  # default limits; see instruments.py
ASIA_FRIENDLY = ("JPY", "AUD", "NZD")


def in_words(minutes: int) -> str:
    m = abs(int(minutes))
    if m < 60:
        txt = f"{m} min"
    elif m < 1440:
        txt = f"{m // 60}h {m % 60}m"
    else:
        txt = f"{m // 1440}d {(m % 1440) // 60}h"
    return f"in {txt}" if minutes >= 0 else f"{txt} ago"


def check(name, status, detail):
    return {"name": name, "status": status, "detail": detail}


def evaluate(instrument: str, price: dict | None, analysis: dict, events: dict, now: datetime) -> dict:
    checks = []
    sess = session_status(now)
    if not sess["market_open"]:
        checks.append(check("Market hours", "fail", "Forex market is closed for the weekend."))
    else:
        checks.append(check("Market hours", "pass", "Market is open."))

    if price is None:
        checks.append(check("Live price", "fail", "No live price for this pair."))
    elif price.get("stale"):
        checks.append(check("Live price", "fail", f"Price is stale ({price['age_seconds']}s old)."))
    else:
        checks.append(check("Live price", "pass", "Price is fresh."))
        mx = MAX_SPREAD_PIPS.get(instrument, 2.5)
        sp = price["spread_pips"]
        checks.append(check("Spread", "fail" if sp > mx else "pass", f"{sp} pips (limit {mx})."))

    tfs = analysis["timeframes"]
    data_bad = [t for t, a in tfs.items() if not a.get("ok") or not a.get("data", {}).get("live")]
    gaps = [t for t, a in tfs.items() if a.get("data", {}).get("quality_ok") is False]
    if data_bad:
        checks.append(check("Data", "fail", f"Not live or not enough candles on: {', '.join(data_bad)}."))
    elif gaps:
        checks.append(check("Data", "warn", f"Data gaps found on: {', '.join(gaps)}."))
    else:
        checks.append(check("Data", "pass", "All timeframes live and clean."))

    ccys = instrument.split("_")
    if not events["known"]:
        checks.append(check("News", "warn", "Economic calendar not connected, so news risk is unknown."))
    elif events["blocking"]:
        e = events["blocking"][0]
        checks.append(check("News", "fail", f"High-impact {e['currency']} event: {e['title']} ({in_words(e['minutes_away'])})."))
    else:
        nxt = events.get("next")
        checks.append(check("News", "pass", f"No high-impact event soon. Next: {nxt['currency']} {nxt['title']} {in_words(nxt['minutes_away'])}." if nxt else "No high-impact events in the next 7 days."))

    active = {s["name"] for s in sess["sessions"] if s["active"]}
    if sess["market_open"]:
        if active & {"London", "New York"}:
            checks.append(check("Session", "pass", f"Active: {', '.join(sorted(active))}."))
        elif any(c in ASIA_FRIENDLY for c in ccys) and active:
            checks.append(check("Session", "pass", f"Asian session suits this pair. Active: {', '.join(sorted(active))}."))
        else:
            checks.append(check("Session", "warn", "Only quiet sessions open; liquidity is lower."))

    h1 = tfs.get("H1", {})
    if h1.get("ok"):
        vs = h1["volatility"]["state"]
        if vs == "low":
            checks.append(check("Volatility", "warn", f"Low 1-hour volatility (ATR {h1['atr_pips']} pips)."))
        elif vs == "high" and (h1["volatility"]["percentile"] or 0) >= 95:
            checks.append(check("Volatility", "warn", f"Unusually high volatility (ATR {h1['atr_pips']} pips)."))
        else:
            checks.append(check("Volatility", "pass", f"{vs.capitalize()} (ATR {h1['atr_pips']} pips)."))

    align = analysis["alignment"]
    checks.append(check("Direction", "warn" if align in ("mixed", "insufficient_data") else "pass",
                        align.replace("_", " ").capitalize() + "."))

    fails = [c for c in checks if c["status"] == "fail"]
    warns = [c for c in checks if c["status"] == "warn"]
    status = "stand_aside" if fails else "caution" if len(warns) >= 2 else "suitable"
    return {"status": status, "checks": checks}
