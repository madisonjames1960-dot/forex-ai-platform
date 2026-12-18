"""Currency strength and the whole-market picture, from live prices and stored candles. No AI.

Strength: every pair the platform watches is quoted against the US dollar, so each currency's move against the
dollar is known directly (the dollar itself is 0). Each score is that move minus the average of all eight, so a
positive score means "stronger than the group" and a negative one "weaker". Measured since the trading day began
(daily candle open) and over the last 5 days.
"""
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.intel.plain import ccy
from app.market_data import service as market
from app.market_data.base import ProviderError
from app.market_data.instruments import MAJORS


def strength_from_changes(changes: dict[str, float | None]) -> list[dict]:
    """changes: instrument -> % change of the pair. Returns currencies strongest first."""
    vs_usd = {"USD": 0.0}
    for inst, ch in changes.items():
        if ch is None:
            continue
        base, quote = inst.split("_")
        if quote == "USD":
            vs_usd[base] = ch
        elif base == "USD":
            vs_usd[quote] = -ch
    if len(vs_usd) < 3:
        return []
    avg = sum(vs_usd.values()) / len(vs_usd)
    rows = [{"currency": c, "name": ccy(c), "score": round(v - avg, 3), "vs_usd_pct": round(v, 3)} for c, v in vs_usd.items()]
    rows.sort(key=lambda r: -r["score"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def strength_sentence(rows: list[dict], period: str) -> str:
    if not rows:
        return f"Not enough price data to compare currencies {period}."
    top, bottom = rows[0], rows[-1]
    if top["score"] - bottom["score"] < 0.15:
        return f"No currency stands out {period}; moves are small (all within about 0.15%)."
    return (f"The {top['name']} is the strongest {period} and the {bottom['name']} the weakest. "
            f"The gap between them is {top['score'] - bottom['score']:.2f}%.")


def changes(db: Session) -> dict:
    """% change of each pair since the day opened and over 5 days, with the price data source."""
    try:
        prices = {p["instrument"]: p for p in market.get_prices()["prices"]}
    except ProviderError as e:
        return {"ok": False, "error": str(e), "today": {}, "five_days": {}, "live": False}
    today, five, live = {}, {}, True
    for inst in MAJORS:
        try:
            d = market.get_candles(db, inst, "D", 6)
        except ProviderError:
            today[inst] = five[inst] = None
            live = False
            continue
        live = live and bool(d.get("live"))
        cs = d["candles"]
        mid = (prices.get(inst) or {}).get("mid")
        today[inst] = round((mid / cs[-1]["open"] - 1) * 100, 3) if mid and cs else None
        five[inst] = round((mid / cs[0]["open"] - 1) * 100, 3) if mid and len(cs) >= 5 else None
    return {"ok": True, "today": today, "five_days": five, "live": live,
            "as_of": datetime.now(timezone.utc).isoformat()}


def movers(today: dict[str, float | None], n: int = 3) -> list[dict]:
    rows = [{"instrument": k, "change_pct": v} for k, v in today.items() if v is not None]
    rows.sort(key=lambda r: -abs(r["change_pct"]))
    return rows[:n]
