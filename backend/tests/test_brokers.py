"""Each user connects their own OANDA demo account; the bot trades on it and never on someone else's."""
import httpx
import pytest
from sqlalchemy import select

from app.db.models import BrokerAccount, Position
from app.db.session import get_db
from app.execution.oanda_broker import OandaBroker
from tests import conftest
from tests.conftest import make_user
from tests.test_oanda_broker import MockOanda
from tests.test_trading import NOW, allow_unknown_calendar, fake, promising_run  # noqa: F401
from app.trading.cycle import run_cycle
from app.core.tenant import as_user
from tests.conftest import automatic

PW = "a-strong-pass-123"
ANN_ACCOUNT = "101-004-1111111-001"
ANN_TOKEN = "a" * 32 + "-" + "b" * 32
BOB_ACCOUNT = "101-004-2222222-001"
BOB_TOKEN = "c" * 32 + "-" + "d" * 32


@pytest.fixture
def oanda_accounts(monkeypatch):
    """One fake OANDA account per (token, account id). Wrong pairs are refused like the real OANDA."""
    books = {(ANN_TOKEN, ANN_ACCOUNT): MockOanda(), (BOB_TOKEN, BOB_ACCOUNT): MockOanda()}
    used = []
    real_init = OandaBroker.__init__

    def init(self, db, token, account_id, environment="practice", transport=None, timeout=10.0, allow_live=False):
        used.append((token, account_id))
        book = books.get((token, account_id))
        handler = book.handler if book else (lambda req: httpx.Response(401, json={"errorMessage": "Insufficient authorization"}))
        real_init(self, db, token, "001", environment, httpx.MockTransport(handler), timeout, allow_live)

    monkeypatch.setattr(OandaBroker, "__init__", init)
    return {"ann": books[(ANN_TOKEN, ANN_ACCOUNT)], "bob": books[(BOB_TOKEN, BOB_ACCOUNT)], "used": used}


def user(client, email, name):
    make_user(email, role="user", name=name)
    r = client.post("/api/auth/login", json={"email": email, "password": PW})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def connect(client, h, account, token, environment="practice"):
    return client.post("/api/brokers", headers=h, json={"account_id": account, "token": token, "environment": environment,
                                                        "label": "My demo"})


def test_connect_check_and_hide_token(client, auth, oanda_accounts):
    conftest.TEST_USER["id"] = None
    ann = user(client, "ann@example.com", "Ann")
    assert connect(client, ann, "12345", ANN_TOKEN).status_code == 400  # not an account number
    assert connect(client, ann, ANN_ACCOUNT, BOB_TOKEN).status_code == 502  # OANDA refuses the pair
    r = connect(client, ann, ANN_ACCOUNT, ANN_TOKEN, environment="live")
    assert r.status_code == 403 and "Real-money" in r.json()["detail"]
    oanda_accounts["ann"].currency = "EUR"
    assert connect(client, ann, ANN_ACCOUNT, ANN_TOKEN).status_code == 409
    oanda_accounts["ann"].currency = "USD"
    r = connect(client, ann, ANN_ACCOUNT, ANN_TOKEN)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["token_hint"].endswith(ANN_TOKEN[-4:]) and ANN_TOKEN not in r.text
    listed = client.get("/api/brokers", headers=ann)
    assert ANN_TOKEN not in listed.text and len(listed.json()["accounts"]) == 1
    assert client.get("/api/brokers", headers=auth).json()["accounts"] == []  # the owner doesn't see Ann's
    db = next(get_db())
    row = db.execute(select(BrokerAccount.token_encrypted).execution_options(all_users=True)).scalar()
    assert row and ANN_TOKEN not in row  # stored encrypted
    db.close()
    assert client.post(f"/api/brokers/{body['id']}/check", headers=ann).json()["ok"] is True
    assert client.post(f"/api/brokers/{body['id']}/check", headers=auth).status_code == 404


def test_each_user_trades_on_their_own_account(client, auth, fake, oanda_accounts):
    conftest.TEST_USER["id"] = None
    ann = user(client, "ann@example.com", "Ann")
    bob = user(client, "bob@example.com", "Bob")
    ids, aids = {}, {}
    for name, h, acct, tok in (("ann", ann, ANN_ACCOUNT, ANN_TOKEN), ("bob", bob, BOB_ACCOUNT, BOB_TOKEN)):
        ids[name] = client.get("/api/auth/me", headers=h).json()["id"]
        aid = aids[name] = connect(client, h, acct, tok).json()["id"]
        r = client.post("/api/system/broker", headers=h, json={"broker": "oanda_practice", "account": aid})
        assert r.status_code == 200, r.text
        db = next(get_db())
        with as_user(db, ids[name]):
            promising_run(db)
        db.close()
        assert client.post("/api/trading/deployments", headers=h, json={"strategy": "always", "instrument": "EUR_USD"}).status_code == 201
        allow_unknown_calendar(client, h)
        client.post("/api/system/mode", headers=h, json={"mode": "paper"})
        automatic(client, h)  # the owner's own switch: trades go out without a tap
        assert client.post("/api/system/new-trades", headers=h, json={"on": True}).status_code == 200
    # Bob can't use Ann's account
    r = client.post("/api/system/broker", headers=bob, json={"broker": "oanda_practice", "account": aids["ann"]})
    assert r.status_code == 404
    for name in ("ann", "bob"):
        db = next(get_db())
        with as_user(db, ids[name]):
            run_cycle(db, NOW)
        db.close()
    assert len(oanda_accounts["ann"].open()) == 1 and len(oanda_accounts["bob"].open()) == 1
    db = next(get_db())
    pos = db.execute(select(Position.user_id, Position.broker).execution_options(all_users=True)).all()
    assert sorted(p[0] for p in pos) == sorted(ids.values()) and all(p[1] == "oanda_practice" for p in pos)
    db.close()
    # Ann closes hers; Bob's stays open at his broker
    pid = client.get("/api/trading/positions?status=open", headers=ann).json()["items"][0]["id"]
    assert client.post(f"/api/trading/positions/{pid}/close", headers=ann, json={"confirm": True}).status_code == 200
    assert len(oanda_accounts["ann"].open()) == 0 and len(oanda_accounts["bob"].open()) == 1


def test_remove_account(client, auth, oanda_accounts):
    conftest.TEST_USER["id"] = None
    ann = user(client, "ann@example.com", "Ann")
    aid = connect(client, ann, ANN_ACCOUNT, ANN_TOKEN).json()["id"]
    client.post("/api/system/broker", headers=ann, json={"broker": "oanda_practice", "account": aid})
    assert client.delete(f"/api/brokers/{aid}", headers=auth).status_code == 404  # not the owner's to remove
    assert client.delete(f"/api/brokers/{aid}", headers=ann).status_code == 204
    assert client.get("/api/brokers", headers=ann).json()["broker"] == "paper"
