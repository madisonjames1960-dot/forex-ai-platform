"""Instruments and timeframes supported in Phase 1."""
from datetime import timedelta

MAJORS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD"]

TIMEFRAMES: dict[str, timedelta] = {
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "H1": timedelta(hours=1),
    "H4": timedelta(hours=4),
    "D": timedelta(days=1),
}


def pip_size(instrument: str) -> float:
    return 0.01 if instrument.endswith("JPY") else 0.0001


def display_name(instrument: str) -> str:
    return instrument.replace("_", "/")


def check_instrument(instrument: str) -> str:
    inst = instrument.upper().replace("/", "_")
    if inst not in MAJORS:
        raise ValueError(f"Unsupported pair: {instrument}")
    return inst
