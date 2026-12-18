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


def _claims(tok):
    import jwt
    return jwt.decode(tok, options={"verify_signature": False})


def test_sign_in_lasts_thirty_days(client, auth):
    c = _claims(auth["Authorization"][7:])
    assert c["exp"] - c["iat"] == 30 * 24 * 3600


def test_refresh_gives_a_fresh_working_sign_in(client, auth):
    r = client.post("/api/auth/refresh", headers=auth)
    assert r.status_code == 200
    new = r.json()["access_token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {new}"}).status_code == 200
    assert client.post("/api/auth/refresh").status_code == 401  # needs a valid sign-in


def test_expired_sign_in_cannot_be_refreshed(client, auth, monkeypatch):
    from app.core.config import get_settings
    from app.core.security import create_access_token
    monkeypatch.setattr(get_settings(), "jwt_expiry_hours", -1)
    old = {"Authorization": f"Bearer {create_access_token(1)}"}
    assert client.post("/api/auth/refresh", headers=old).status_code == 401
    assert client.get("/api/auth/me", headers=old).status_code == 401


def test_old_sign_in_without_version_still_works(client, auth):
    import jwt
    from datetime import datetime, timedelta, timezone
    from app.core.config import get_settings
    now = datetime.now(timezone.utc)  # a sign-in made before this change carries no "ver"
    tok = jwt.encode({"sub": "1", "iat": now, "exp": now + timedelta(hours=1), "typ": "access"},
                     get_settings().jwt_secret, algorithm="HS256")
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_sign_out_everywhere_ends_every_sign_in(client, auth):
    other = client.post("/api/auth/login", json={"email": "owner@example.com", "password": "a-strong-pass-123"}).json()
    other_h = {"Authorization": f"Bearer {other['access_token']}"}
    assert client.post("/api/auth/sign-out-everywhere", headers=auth).status_code == 204
    for h in (auth, other_h):
        assert client.get("/api/auth/me", headers=h).status_code == 401
        assert client.post("/api/auth/refresh", headers=h).status_code == 401
    fresh = client.post("/api/auth/login", json={"email": "owner@example.com", "password": "a-strong-pass-123"}).json()
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh['access_token']}"}).status_code == 200
