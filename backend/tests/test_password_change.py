"""In-app password change: current password required, policy, rate limit, other sessions signed out."""

PW = "a-strong-pass-123"


def change(client, token, current=PW, new="Brand-new-pass-77", confirm=None):
    return client.post("/api/auth/change-password", headers={"Authorization": f"Bearer {token}"},
                       json={"current_password": current, "new_password": new, "confirm_password": confirm or new})


def login(client, pw=PW):
    return client.post("/api/auth/login", json={"email": "owner@example.com", "password": pw})


def test_change_password_works_and_signs_out_other_devices(client, auth):
    other = login(client).json()["access_token"]
    mine = login(client).json()["access_token"]
    r = change(client, mine)
    assert r.status_code == 200
    fresh = r.json()["access_token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {other}"}).status_code == 401
    assert login(client).status_code == 401
    assert login(client, "Brand-new-pass-77").status_code == 200


def test_change_password_checks(client, auth):
    t = login(client).json()["access_token"]
    assert change(client, t, current="wrong-password-1").json()["detail"] == "Your current password is not correct."
    assert "don't match" in change(client, t, confirm="Something-else-99").json()["detail"]
    assert "different" in change(client, t, new=PW).json()["detail"]
    assert change(client, t, new="short").status_code == 422
    assert "repetitive" in change(client, t, new="aaaaaaaaaaaa").json()["detail"]
    assert "email name" in change(client, t, new="owner-is-me-2026").json()["detail"]
    assert client.post("/api/auth/change-password", json={}).status_code == 401  # must be signed in


def test_change_password_rate_limited(client, auth):
    t = login(client).json()["access_token"]
    for _ in range(5):
        assert change(client, t, current="wrong-password-1").status_code == 400
    r = change(client, t)  # even the right password waits now
    assert r.status_code == 429
