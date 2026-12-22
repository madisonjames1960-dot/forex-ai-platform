"""Market endpoints. The OANDA adapter is tested against recorded-format responses via a mock transport;
no network calls are made and no data is shown to users from these fixtures."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.market_data import service
from app.market_data.adapters.oanda import OandaAdapter, parse_time
from app.market_data.base import ProviderError
from app.db.session import get_db


def oanda_transport(status=200, prices=None, candles=None):
    def handler(request: httpx.Request):
        assert request.headers["authorization"] == "Bearer tok"
        if request.url.path.endswith("/pricing"):
            return httpx.Response(status, json={"prices": prices or []})
        if "/candles" in request.url.path:
            return httpx.Response(status, json={"candles": candles or []})
        if request.url.path.endswith("/summary"):
            return httpx.Response(status, json={"account": {"currency": "USD", "alias": "Primary", "balance": "100000"}})
        return httpx.Response(404, json={"errorMessage": "nope"})
    return httpx.MockTransport(handler)


def ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


def test_parse_time_nanoseconds():
    assert parse_time("2026-12-17T15:00:00.123456789Z") == datetime(2026, 12, 17, 15, 0, 0, 123456, tzinfo=timezone.utc)


def test_prices_not_configured_says_so(client, auth):
    r = client.get("/api/market/prices", headers=auth)
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "provider_not_configured"


def test_prices_from_adapter(client, auth):
    now = datetime.now(timezone.utc)
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(prices=[
        {"instrument": "EUR_USD", "time": ts(now), "bids": [{"price": "1.10000"}], "asks": [{"price": "1.10012"}],
         "tradeable": True},
        {"instrument": "USD_JPY", "time": ts(now), "bids": [{"price": "150.000"}], "asks": [{"price": "150.015"}],
         "tradeable": True},
        {"instrument": "GBP_USD", "time": ts(now), "bids": [], "asks": [], "tradeable": False},  # unusable -> skipped
    ])))
    body = client.get("/api/market/prices", headers=auth).json()
    by = {p["instrument"]: p for p in body["prices"]}
    assert by["EUR_USD"]["spread_pips"] == 1.2
    assert by["USD_JPY"]["spread_pips"] == 1.5
    assert "GBP_USD" in body["missing"]


def test_bad_token_error_message(client, auth):
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(status=401)))
    r = client.get("/api/market/prices", headers=auth)
    assert r.status_code == 502 and "401" in r.json()["detail"]["message"]


def test_candles_validated_and_stored_then_cache_fallback(client, auth):
    t0 = datetime(2026, 12, 16, 8, tzinfo=timezone.utc)
    candles = [{"time": ts(t0 + timedelta(hours=i)), "volume": 50, "complete": i < 4,
                "mid": {"o": "1.1", "h": "1.2", "l": "1.0", "c": "1.15"}} for i in range(5)]
    candles.append(candles[1])  # duplicate
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(candles=candles)))
    body = client.get("/api/market/candles/EUR_USD?tf=H1&count=50", headers=auth).json()
    assert body["live"] is True and len(body["candles"]) == 5
    assert body["quality"]["duplicates_removed"] == 1 and body["quality"]["last_bar_complete"] is False

    # Provider goes down -> stored candles are returned, clearly marked as not live.
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(status=500)))
    body = client.get("/api/market/candles/EUR_USD?tf=H1&count=50", headers=auth).json()
    assert body["live"] is False and body["source"] == "database_cache" and len(body["candles"]) == 5
    assert "Live fetch failed" in body["warning"]


def test_candles_reject_bad_input(client, auth):
    assert client.get("/api/market/candles/DOGE_USD", headers=auth).status_code == 404
    assert client.get("/api/market/candles/EUR_USD?tf=Y", headers=auth).status_code == 422


def test_provider_test_hides_balance(client, auth):
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport()))
    r = client.post("/api/market/provider/test", headers=auth).json()
    assert r["ok"] and "balance" not in json.dumps(r)


def test_system_status_defaults_are_safe(client, auth):
    s = client.get("/api/system/status", headers=auth).json()
    assert s["mode"] == "analysis_only" and s["new_trades_enabled"] is False
    assert s["live_trading_available"] is False and s["data_provider"]["configured"] is False


def test_adapter_requires_credentials():
    with pytest.raises(ProviderError):
        OandaAdapter("", "")


@pytest.fixture
def db():
    gen = get_db()
    s = next(gen)
    yield s
    s.close()


def test_broker_candle_failure_falls_back_to_platform_live_data(db, monkeypatch):
    """When the user's broker feed fails, live candles from the platform's own data account beat stored ones."""
    t0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
    candles = [{"time": ts(t0 + timedelta(hours=i)), "volume": 5, "complete": i < 4,
                "mid": {"o": "2650", "h": "2652", "l": "2648", "c": "2651"}} for i in range(5)]
    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(candles=candles)))

    class Feed:
        feed_key = 987654
        def get_candles(self, *a):
            raise ProviderError("Exness asked us to slow down")

    monkeypatch.setattr(service, "adapter_for", lambda db, inst: Feed())
    body = service.get_candles(db, "XAU_USD", "H1", 50)
    assert body["live"] is True and body["source"] != "database_cache" and len(body["candles"]) == 5

    service.set_adapter(OandaAdapter("tok", "001", transport=oanda_transport(status=500)))
    body = service.get_candles(db, "XAU_USD", "H1", 50)
    assert body["live"] is False and body["source"] == "database_cache" and "slow down" in body["warning"]
