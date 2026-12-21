"""Pro upgrade A: catalogue, per-user instrument list, broker discovery with real specs, BTC only where offered."""
import httpx

from app.market_data import service, specs
from app.market_data.adapters.oanda import OandaAdapter
from app.market_data.instruments import CATALOGUE, conversion_pairs, quote_to_usd

OANDA_INSTRUMENTS = [
    {"name": "EUR_USD", "type": "CURRENCY", "pipLocation": -4, "displayPrecision": 5, "tradeUnitsPrecision": 0,
     "minimumTradeSize": "1", "maximumOrderUnits": "100000000", "marginRate": "0.0333",
     "financing": {"longRate": "-0.0123", "shortRate": "0.0045"}},
    {"name": "EUR_GBP", "type": "CURRENCY", "pipLocation": -4, "displayPrecision": 5, "tradeUnitsPrecision": 0,
     "minimumTradeSize": "1", "maximumOrderUnits": "100000000", "marginRate": "0.05"},
    {"name": "XAU_USD", "type": "METAL", "pipLocation": -2, "displayPrecision": 3, "tradeUnitsPrecision": 0,
     "minimumTradeSize": "1", "maximumOrderUnits": "10000", "marginRate": "0.05"},
]


def test_catalogue_contents():
    kinds = {k: [i for i, v in CATALOGUE.items() if v.kind == k] for k in ("major", "minor", "exotic", "metal", "crypto")}
    assert len(kinds["major"]) == 7 and len(kinds["minor"]) >= 14 and "USD_ZAR" in kinds["exotic"]
    assert kinds["metal"] == ["XAU_USD", "XAG_USD"] and kinds["crypto"] == ["BTC_USD"]
    assert CATALOGUE["BTC_USD"].broker_dependent and not CATALOGUE["XAU_USD"].broker_dependent
    assert not any("DOGE" in i or "SHIB" in i for i in CATALOGUE)  # forex platform, no meme coins
    assert conversion_pairs(["EUR_GBP", "AUD_JPY"]) == ["GBP_USD", "USD_JPY"]
    assert quote_to_usd("EUR_GBP", {"GBP_USD": 1.25}) == 1.25
    assert abs(quote_to_usd("AUD_JPY", {"USD_JPY": 150.0}) - 1 / 150) < 1e-12
    assert quote_to_usd("EUR_GBP", {}) is None


def test_oanda_spec_parsing():
    out = specs.oanda_specs(OANDA_INSTRUMENTS, ["EUR_USD", "XAU_USD", "BTC_USD"])
    assert out["EUR_USD"]["min_units"] == 1 and out["EUR_USD"]["unit_step"] == 1 and out["EUR_USD"]["pip"] == 0.0001
    assert out["XAU_USD"]["pip"] == 0.01 and out["XAU_USD"]["max_units"] == 10000
    assert out["BTC_USD"] == {"available": False}  # not listed -> not offered


def test_catalogue_api_choose_and_btc_only_when_listed(client, auth, monkeypatch):
    def handler(req: httpx.Request):
        if req.url.path.endswith("/instruments"):
            return httpx.Response(200, json={"instruments": OANDA_INSTRUMENTS})
        return httpx.Response(404, json={})
    service.set_adapter(OandaAdapter("tok", "001", transport=httpx.MockTransport(handler)))
    r = client.post("/api/market/catalogue/refresh", headers=auth).json()
    rows = {x["instrument"]: x for x in r["instruments"]}
    assert rows["XAU_USD"]["priced"] is True and rows["BTC_USD"]["priced"] is False and rows["USD_ZAR"]["priced"] is False
    assert rows["EUR_USD"]["enabled"] and not rows["XAU_USD"]["enabled"]
    r = client.put("/api/market/catalogue", headers=auth, json={"enabled": ["EUR_USD", "XAU_USD", "eur/gbp"]})
    assert r.status_code == 200
    assert {x["instrument"] for x in r.json()["instruments"] if x["enabled"]} == {"EUR_USD", "XAU_USD", "EUR_GBP"}
    assert client.put("/api/market/catalogue", headers=auth, json={"enabled": ["DOGE_USD"]}).status_code == 422
    assert client.put("/api/market/catalogue", headers=auth, json={"enabled": []}).status_code == 422
    names = [x["instrument"] for x in client.get("/api/market/instruments", headers=auth).json()["instruments"]]
    assert names == ["EUR_USD", "EUR_GBP", "XAU_USD"]  # chosen AND priced, catalogue order


def test_spec_for_paper_uses_data_account_and_btc_is_blocked_until_listed(client, auth):
    from app.db.session import get_db
    from app.market_data.specs import spec_for
    db = next(client.app.dependency_overrides.get(get_db, get_db)())
    try:
        from app.core import tenant
        bind = getattr(tenant, "bind_user", None)
        if bind:
            bind(db, 1)
        sp = spec_for(db, "BTC_USD")
        assert sp.available is False and "BTC/USD" in sp.note
    finally:
        db.close()


def test_every_pair_can_be_chosen_and_each_has_a_plain_reason(client, auth):
    """A user complaint: only 20 pairs could be chosen and blocked pairs gave no reason."""
    from app.db.models import StrategyDeployment
    from app.db.session import get_db
    from tests.test_trading import promising_run

    def handler(req: httpx.Request):
        if req.url.path.endswith("/instruments"):
            return httpx.Response(200, json={"instruments": OANDA_INSTRUMENTS})
        return httpx.Response(404, json={})
    service.set_adapter(OandaAdapter("tok", "001", transport=httpx.MockTransport(handler)))
    client.post("/api/market/catalogue/refresh", headers=auth)
    every = list(CATALOGUE)
    r = client.put("/api/market/catalogue", headers=auth, json={"enabled": every})
    assert r.status_code == 200, r.text
    rows = {x["instrument"]: x for x in r.json()["instruments"]}
    assert all(rows[i]["enabled"] for i in every) and len(every) > 20
    assert rows["USD_ZAR"]["status"] == "no_prices" and "price feed" in rows["USD_ZAR"]["reason"]
    assert rows["XAU_USD"]["status"] == "needs_lab" and "Lab" in rows["XAU_USD"]["reason"]
    db = next(get_db())
    promising_run(db, strategy="trend", inst="XAG_USD")  # not a registered strategy: doesn't count
    promising_run(db, strategy="breakout", inst="XAU_USD")
    run = promising_run(db, strategy="breakout", inst="EUR_GBP")
    db.add(StrategyDeployment(strategy="breakout", instrument="EUR_GBP", version="1.0", params={}, enabled=True,
                              enabled_by="x", backtest_run_id=run.id))
    db.commit()
    rows = {x["instrument"]: x for x in client.get("/api/market/catalogue", headers=auth).json()["instruments"]}
    assert rows["EUR_GBP"]["status"] == "trading" and rows["EUR_GBP"]["bot_on"] == 1
    assert rows["XAU_USD"]["status"] == "ready" and rows["XAU_USD"]["passed_strategies"] == 1
    assert rows["XAG_USD"]["status"] in ("needs_lab", "no_prices")
    client.put("/api/market/catalogue", headers=auth, json={"enabled": ["EUR_USD"]})
    rows = {x["instrument"]: x for x in client.get("/api/market/catalogue", headers=auth).json()["instruments"]}
    assert rows["XAU_USD"]["status"] == "off" and "Switched off" in rows["XAU_USD"]["reason"]
