"""Instrument catalogue (internal names use OANDA style, e.g. EUR_USD, XAU_USD).

The catalogue says what each instrument IS (currencies, pip, typical costs). What a broker actually OFFERS and its
exact contract specifications come from broker discovery (app/market_data/specs.py) and always win when known.
Forex only: majors, minors, selected exotics, gold, silver — and BTC_USD only as a broker-supported CFD
(never shown or traded unless the connected broker lists it). No meme coins or general crypto.
"""
from dataclasses import dataclass
from datetime import timedelta

MAJORS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD"]

TIMEFRAMES: dict[str, timedelta] = {
    "M1": timedelta(minutes=1),
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "M30": timedelta(minutes=30),
    "H1": timedelta(hours=1),
    "H4": timedelta(hours=4),
    "D": timedelta(days=1),
    "W": timedelta(weeks=1),
}


@dataclass(frozen=True)
class Instrument:
    symbol: str
    kind: str                  # major | minor | exotic | metal | crypto
    pip: float
    digits: int                # usual price precision
    typical_spread_pips: float
    max_spread_pips: float     # default limit; the user's spread multiplier and broker data can tighten it
    contract_size: float       # units in one standard lot (MetaTrader style)
    broker_dependent: bool = False  # only offered when the connected broker lists it

    @property
    def base(self) -> str:
        return self.symbol.split("_")[0]

    @property
    def quote(self) -> str:
        return self.symbol.split("_")[1]


def _fx(sym, kind, typ, mx):
    jpy = sym.endswith("JPY")
    return Instrument(sym, kind, 0.01 if jpy else 0.0001, 3 if jpy else 5, typ, mx, 100000)


CATALOGUE: dict[str, Instrument] = {i.symbol: i for i in [
    # majors (spread limits unchanged from before)
    _fx("EUR_USD", "major", 1.4, 2.0), _fx("GBP_USD", "major", 1.8, 2.5), _fx("USD_JPY", "major", 1.4, 2.0),
    _fx("AUD_USD", "major", 1.6, 2.5), _fx("USD_CAD", "major", 2.2, 3.0), _fx("USD_CHF", "major", 2.0, 3.0),
    _fx("NZD_USD", "major", 2.2, 3.0),
    # minors (crosses)
    _fx("EUR_GBP", "minor", 1.6, 3.0), _fx("EUR_JPY", "minor", 2.0, 3.5), _fx("GBP_JPY", "minor", 3.0, 5.0),
    _fx("EUR_CHF", "minor", 2.2, 4.0), _fx("EUR_AUD", "minor", 2.8, 5.0), _fx("EUR_CAD", "minor", 2.8, 5.0),
    _fx("EUR_NZD", "minor", 4.0, 7.0), _fx("GBP_CHF", "minor", 3.2, 6.0), _fx("GBP_AUD", "minor", 3.5, 6.0),
    _fx("GBP_CAD", "minor", 3.5, 6.0), _fx("AUD_JPY", "minor", 2.2, 4.0), _fx("CAD_JPY", "minor", 2.6, 4.5),
    _fx("CHF_JPY", "minor", 2.8, 5.0), _fx("NZD_JPY", "minor", 2.8, 5.0), _fx("AUD_NZD", "minor", 3.0, 5.0),
    _fx("AUD_CAD", "minor", 2.8, 5.0),
    # selected exotics (wide spreads, demo-first)
    _fx("USD_SGD", "exotic", 3.0, 8.0), _fx("USD_HKD", "exotic", 4.0, 15.0), _fx("USD_SEK", "exotic", 35.0, 80.0),
    _fx("USD_NOK", "exotic", 35.0, 80.0), _fx("USD_ZAR", "exotic", 90.0, 200.0), _fx("USD_MXN", "exotic", 60.0, 150.0),
    # metals: gold pip 0.01 (cents), silver pip 0.0001 — as OANDA defines them
    Instrument("XAU_USD", "metal", 0.01, 2, 30.0, 70.0, 100),
    Instrument("XAG_USD", "metal", 0.0001, 4, 250.0, 500.0, 5000),
    # crypto CFD — only where the broker offers it
    Instrument("BTC_USD", "crypto", 1.0, 2, 40.0, 120.0, 1, broker_dependent=True),
]}

ALL = list(CATALOGUE)
KINDS = {"major": "Major pairs", "minor": "Minor pairs (crosses)", "exotic": "Exotic pairs", "metal": "Metals",
         "crypto": "Crypto CFD (broker-supported only)"}


def get(instrument: str) -> Instrument:
    return CATALOGUE[instrument]


def pip_size(instrument: str) -> float:
    i = CATALOGUE.get(instrument)
    if i:
        return i.pip
    return 0.01 if instrument.endswith("JPY") else 0.0001


def display_name(instrument: str) -> str:
    return instrument.replace("_", "/")


def check_instrument(instrument: str) -> str:
    inst = instrument.upper().replace("/", "_")
    if inst not in CATALOGUE:
        raise ValueError(f"Unsupported instrument: {instrument}")
    return inst


def usd_pair_for(currency: str) -> tuple[str, bool] | None:
    """The catalogue pair that converts `currency` to USD, and whether USD is its base (then invert)."""
    if currency == "USD":
        return None
    if f"{currency}_USD" in CATALOGUE:
        return f"{currency}_USD", False
    if f"USD_{currency}" in CATALOGUE:
        return f"USD_{currency}", True
    return None


def conversion_pairs(instruments: list[str]) -> list[str]:
    """Extra pairs whose prices are needed to value these instruments in USD (crosses like EUR_GBP need GBP_USD)."""
    need = []
    for inst in instruments:
        q = CATALOGUE[inst].quote if inst in CATALOGUE else inst.split("_")[1]
        p = usd_pair_for(q)
        if p and p[0] not in instruments and p[0] not in need:
            need.append(p[0])
    return need


def quote_to_usd(instrument: str, mids: dict[str, float], price: float | None = None) -> float | None:
    """US dollars per 1 unit of the instrument's QUOTE currency, from mid prices. None if a price is missing."""
    q = instrument.split("_")[1]
    if q == "USD":
        return 1.0
    pair = usd_pair_for(q)
    if not pair:
        return None
    sym, invert = pair
    px = price if sym == instrument and price else mids.get(sym)
    if not px:
        return None
    return 1.0 / px if invert else px


def lots(instrument: str, units: float) -> float:
    """Units as standard lots (MetaTrader style), rounded down to 0.01 lot."""
    ins = CATALOGUE.get(instrument)
    size = ins.contract_size if ins else 100000
    return int(round(float(units) / size * 100, 6)) / 100
