"""Sign-up, email confirmation, password reset and the owner's Admin page."""
import re

import pytest

from app.core import email as mail
from app.core.config import get_settings
from tests import conftest
from tests.conftest import automatic

PW = "a-strong-pass-123"


@pytest.fixture
def inbox(monkeypatch):
    sent = []
    monkeypatch.setattr(get_settings(), "resend_api_key", "re_test")
    monkeypatch.setattr(mail, "send", lambda to, subject, text: sent.append({"to": to, "subject": subject, "text": text}))
    return sent


def link_token(msg):
    return re.search(r"token=([\w-]+)", msg["text"]).group(1)


def signup(client, email="ann@example.com", name="Ann"):
    return client.post("/api/auth/register", json={"name": name, "email": email, "password": PW})


def test_signup_needs_owner_first(client):
    assert signup(client).status_code == 409


def test_signup_with_email_link(client, auth, inbox):
    conftest.TEST_USER["id"] = None
    r = signup(client)
    assert r.status_code == 201 and r.json()["status"] == "check_email"
    assert len(inbox) == 1 and inbox[0]["to"] == "ann@example.com" and "/verify?token=" in inbox[0]["text"]
    r = client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW})
    assert r.status_code == 403 and "confirm your email" in r.json()["detail"]
    r = client.post("/api/auth/verify", json={"token": link_token(inbox[0])})
    assert r.status_code == 200
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    me = client.get("/api/auth/me", headers=h).json()
    assert me["role"] == "user" and me["email_verified"] is True
    assert client.get("/api/trading/positions", headers=h).status_code == 200
    assert client.post("/api/auth/verify", json={"token": link_token(inbox[0])}).status_code == 400  # one use only
    assert client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW}).status_code == 200
    assert client.get("/api/admin/users", headers=h).status_code == 403  # not the owner


def test_same_answer_for_existing_email(client, auth, inbox):
    conftest.TEST_USER["id"] = None
    a = signup(client)
    b = signup(client)
    c = signup(client, email="owner@example.com")
    assert a.json() == b.json() == c.json()
    from sqlalchemy import func, select
    from app.db.models import User
    from app.db.session import get_db
    db = next(get_db())
    assert db.scalar(select(func.count(User.id))) == 2
    db.close()


def test_signup_without_email_waits_for_owner(client, auth):
    conftest.TEST_USER["id"] = None
    r = signup(client)
    assert r.status_code == 201 and r.json()["status"] == "pending_approval"
    r = client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW})
    assert r.status_code == 403 and "approval" in r.json()["detail"]
    users = client.get("/api/admin/users", headers=auth).json()["users"]
    ann = next(u for u in users if u["email"] == "ann@example.com")
    assert ann["email_verified"] is False
    assert client.post(f"/api/admin/users/{ann['id']}/approve", headers=auth).status_code == 200
    assert client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW}).status_code == 200
    assert client.post("/api/auth/forgot", json={"email": "ann@example.com"}).status_code == 503


def test_owner_can_close_signups_and_block_users(client, auth):
    conftest.TEST_USER["id"] = None
    p = client.get("/api/admin/platform", headers=auth).json()
    assert p["signups_open"] is True and p["email_ready"] is False
    signup(client)
    ann = next(u for u in client.get("/api/admin/users", headers=auth).json()["users"] if u["email"] == "ann@example.com")
    client.post(f"/api/admin/users/{ann['id']}/approve", headers=auth)
    h = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW}).json()["access_token"]}
    assert client.post("/api/system/mode", headers=h, json={"mode": "paper"}).status_code == 200
    automatic(client, h)  # the owner's own switch: trades go out without a tap
    r = client.post(f"/api/admin/users/{ann['id']}/active", headers=auth, json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False
    assert client.get("/api/auth/me", headers=h).status_code == 401  # signed out at once
    assert client.post("/api/auth/login", json={"email": "ann@example.com", "password": PW}).status_code == 401
    me = client.get("/api/auth/me", headers=auth).json()
    assert client.post(f"/api/admin/users/{me['id']}/active", headers=auth, json={"active": False}).status_code == 409
    r = client.put("/api/admin/platform", headers=auth, json={"signups_open": False, "ai_user_daily_limit": 10, "max_users": 50})
    assert r.status_code == 200 and r.json()["signups_open"] is False
    assert signup(client, email="cid@example.com").status_code == 403
    assert client.get("/api/auth/setup-status").json()["signups_open"] is False


def test_max_users_and_rate_limit(client, auth):
    conftest.TEST_USER["id"] = None
    client.put("/api/admin/platform", headers=auth, json={"signups_open": True, "ai_user_daily_limit": 10, "max_users": 2})
    assert signup(client, email="a1@example.com").status_code == 201
    assert signup(client, email="a2@example.com").status_code == 403  # full
    client.put("/api/admin/platform", headers=auth, json={"signups_open": True, "ai_user_daily_limit": 10, "max_users": 100})
    codes = [signup(client, email=f"b{i}@example.com").status_code for i in range(6)]
    assert codes[:3] == [201, 201, 201] and codes[-1] == 429  # 5 per address per hour, counting the two above


def test_password_reset(client, auth, inbox):
    conftest.TEST_USER["id"] = None
    old = client.get("/api/auth/me", headers=auth)
    assert old.status_code == 200
    assert client.post("/api/auth/forgot", json={"email": "nobody@example.com"}).status_code == 200
    assert inbox == []
    assert client.post("/api/auth/forgot", json={"email": "owner@example.com"}).status_code == 200
    assert len(inbox) == 1 and "/reset?token=" in inbox[0]["text"]
    client.post("/api/auth/forgot", json={"email": "owner@example.com"})
    assert len(inbox) == 1  # no second email within 2 minutes
    r = client.post("/api/auth/reset", json={"token": link_token(inbox[0]), "password": "a-new-pass-4567"})
    assert r.status_code == 200
    assert client.get("/api/auth/me", headers=auth).status_code == 401  # old sign-ins end
    assert client.post("/api/auth/login", json={"email": "owner@example.com", "password": "a-new-pass-4567"}).status_code == 200
    assert client.post("/api/auth/reset", json={"token": link_token(inbox[0]), "password": "x" * 12}).status_code == 400
