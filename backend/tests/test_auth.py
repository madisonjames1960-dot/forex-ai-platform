def test_setup_requires_correct_key(client):
    assert client.get("/api/auth/setup-status").json() == {"needs_setup": True}
    r = client.post("/api/auth/setup", json={"setup_key": "wrong", "name": "X", "email": "a@b.com",
                                             "password": "a-strong-pass-123"})
    assert r.status_code == 403


def test_setup_only_once(client, auth):
    assert client.get("/api/auth/setup-status").json() == {"needs_setup": False}
    r = client.post("/api/auth/setup", json={"setup_key": "test-setup-key", "name": "Y", "email": "y@b.com",
                                             "password": "a-strong-pass-123"})
    assert r.status_code == 409


def test_short_password_rejected(client):
    r = client.post("/api/auth/setup", json={"setup_key": "test-setup-key", "name": "X", "email": "a@b.com",
                                             "password": "short"})
    assert r.status_code == 422


def test_login_and_me(client, auth):
    r = client.post("/api/auth/login", json={"email": "OWNER@example.com", "password": "a-strong-pass-123"})
    assert r.status_code == 200
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["email"] == "owner@example.com"


def test_wrong_password_and_lockout(client, auth):
    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "owner@example.com", "password": "nope-nope-nope"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"email": "owner@example.com", "password": "a-strong-pass-123"})
    assert r.status_code == 429  # locked even with the right password


def test_protected_routes_need_token(client):
    assert client.get("/api/system/status").status_code == 401
    assert client.get("/api/market/prices").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_audit_records_login(client, auth):
    client.post("/api/auth/login", json={"email": "owner@example.com", "password": "bad-password-x"})
    actions = [i["action"] for i in client.get("/api/system/audit", headers=auth).json()["items"]]
    assert "auth.owner_created" in actions and "auth.login_failed" in actions
    assert not any("password" in str(i["detail"]).lower() for i in client.get("/api/system/audit", headers=auth).json()["items"])
