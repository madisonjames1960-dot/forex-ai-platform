"""OANDA v20 REST adapter (read-only market data in Phase 1).

Docs: https://developer.oanda.com/rest-live-v20/introduction/
Practice host: api-fxpractice.oanda.com   Live host: api-fxtrade.oanda.com
"""
from datetime import datetime, timezone

import httpx

from app.market_data.base import Bar, MarketDataAdapter, ProviderError, ProviderNotConfigured, Quote

HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}


def parse_time(value: str) -> datetime:
    """OANDA sends RFC3339 with nanoseconds, e.g. 2026-12-17T15:00:00.000000000Z."""
    v = value.rstrip("Z")
    if "." in v:
        main, frac = v.split(".", 1)
        v = f"{main}.{frac[:6].ljust(6, '0')}"
    return datetime.fromisoformat(v).replace(tzinfo=timezone.utc)


class OandaAdapter(MarketDataAdapter):
    name = "oanda"

    def __init__(self, token: str, account_id: str, environment: str = "practice",
                 transport: httpx.BaseTransport | None = None, timeout: float = 10.0):
        if not token or not account_id:
            raise ProviderNotConfigured("OANDA is not connected. Add OANDA_API_TOKEN and OANDA_ACCOUNT_ID.")
        self.account_id = account_id
        self.environment = environment
        self._client = httpx.Client(
            base_url=HOSTS[environment],
            headers={
                "Authorization": f"Bearer {token}",
                "Accept-Datetime-Format": "RFC3339",
                "Content-Type": "application/json",
            },
            timeout=timeout,
            transport=transport,
        )

    def _get(self, path: str, params: dict | None = None) -> dict:
        try:
            r = self._client.get(path, params=params)
        except httpx.TimeoutException:
            raise ProviderError("OANDA did not respond in time.")
        except httpx.HTTPError:
            raise ProviderError("Could not reach OANDA. Check the internet connection.")
        if r.status_code == 401:
            raise ProviderError("OANDA rejected the API token (401). Check OANDA_API_TOKEN.")
        if r.status_code == 403:
            raise ProviderError("OANDA refused access (403). Check the account ID and token belong together.")
        if r.status_code == 429:
            raise ProviderError("OANDA rate limit reached. Slow down and retry.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("errorMessage", "")
            except ValueError:
                msg = ""
            raise ProviderError(f"OANDA error {r.status_code}: {msg}"[:200])
        try:
            return r.json()
        except ValueError:
            raise ProviderError("OANDA sent a response that is not valid JSON.")

    def get_quotes(self, instruments: list[str]) -> list[Quote]:
        data = self._get(f"/v3/accounts/{self.account_id}/pricing", {"instruments": ",".join(instruments)})
        quotes = []
        for p in data.get("prices", []):
            bids, asks = p.get("bids") or [], p.get("asks") or []
            if not bids or not asks:
                continue  # no usable price; never fill in a guess
            quotes.append(Quote(
                instrument=p["instrument"],
                time=parse_time(p["time"]),
                bid=float(bids[0]["price"]),
                ask=float(asks[0]["price"]),
                tradeable=bool(p.get("tradeable", False)),
            ))
        return quotes

    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Bar]:
        data = self._get(f"/v3/instruments/{instrument}/candles",
                         {"granularity": granularity, "count": count, "price": "M"})
        bars = []
        for c in data.get("candles", []):
            mid = c.get("mid")
            if not mid:
                continue
            bars.append(Bar(
                time=parse_time(c["time"]),
                open=float(mid["o"]), high=float(mid["h"]), low=float(mid["l"]), close=float(mid["c"]),
                volume=int(c.get("volume", 0)),
                complete=bool(c.get("complete", False)),
            ))
        return bars

    def get_candles_page(self, instrument: str, granularity: str, start: datetime, count: int = 5000,
                         include_first: bool = True) -> list[Bar]:
        params = {"granularity": granularity, "price": "MBA", "count": min(count, 5000),
                  "from": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z"),
                  "includeFirst": "true" if include_first else "false"}
        data = self._get(f"/v3/instruments/{instrument}/candles", params)
        bars = []
        for c in data.get("candles", []):
            mid, bid, ask = c.get("mid"), c.get("bid"), c.get("ask")
            if not mid:
                continue
            spread = float(ask["o"]) - float(bid["o"]) if bid and ask else None
            bars.append(Bar(time=parse_time(c["time"]), open=float(mid["o"]), high=float(mid["h"]),
                            low=float(mid["l"]), close=float(mid["c"]), volume=int(c.get("volume", 0)),
                            complete=bool(c.get("complete", False)),
                            spread=spread if spread is not None and spread >= 0 else None))
        return bars

    def get_instruments(self) -> list[dict]:
        """Everything this OANDA account can trade, with OANDA's own specs."""
        return self._get(f"/v3/accounts/{self.account_id}/instruments").get("instruments", [])

    def test_connection(self) -> dict:
        data = self._get(f"/v3/accounts/{self.account_id}/summary")
        acc = data.get("account", {})
        # Only non-sensitive fields are returned.
        return {"ok": True, "environment": self.environment, "currency": acc.get("currency"),
                "account_alias": acc.get("alias")}
