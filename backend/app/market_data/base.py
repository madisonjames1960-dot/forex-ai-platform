"""Provider-neutral data types and the adapter interface.

Any data source (OANDA, cTrader, ...) implements MarketDataAdapter. The rest of the app
only sees these types, so a provider can be swapped without touching strategy code.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime


class ProviderError(Exception):
    """The provider could not be reached or returned an error. Message is safe to show the user."""


class ProviderNotConfigured(ProviderError):
    pass


@dataclass(frozen=True)
class Quote:
    instrument: str
    time: datetime  # provider timestamp (UTC)
    bid: float
    ask: float
    tradeable: bool


@dataclass(frozen=True)
class Bar:
    time: datetime  # candle open time (UTC)
    open: float
    high: float
    low: float
    close: float
    volume: int  # provider tick count only
    complete: bool
    spread: float | None = None  # ask - bid at candle open, when the provider gives bid/ask


class MarketDataAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def get_quotes(self, instruments: list[str]) -> list[Quote]: ...

    @abstractmethod
    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Bar]: ...

    @abstractmethod
    def test_connection(self) -> dict: ...

    def get_candles_page(self, instrument: str, granularity: str, start: datetime, count: int,
                         include_first: bool = True) -> list[Bar]:
        """History download: up to `count` candles starting at `start`, with spread if available."""
        raise NotImplementedError
