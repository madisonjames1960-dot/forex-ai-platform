"""Moving saved broker keys to ENCRYPTION_KEY, so a server with a different JWT_SECRET can still read them."""
from sqlalchemy import select

from app.core import crypto
from app.core.config import Settings, get_settings
from app.db.models import BrokerAccount
from app.notify.vapid import derive
from tests.test_trading import db  # noqa: F401


def _add(db, token_encrypted):
    from tests.conftest import TEST_USER
    row = BrokerAccount(kind="oanda", environment="practice", account_id="001", token_encrypted=token_encrypted,
                        user_id=TEST_USER["id"])
    db.add(row)
    db.commit()
    return row


def test_old_tokens_move_and_a_new_server_can_read_them(client, auth, db, monkeypatch):
    s = get_settings()
    old = crypto.encrypt("secret-token")  # saved under the JWT_SECRET key (no ENCRYPTION_KEY yet)
    row = _add(db, old)
    monkeypatch.setattr(s, "encryption_key", "a-long-random-shared-value-for-both-servers-123456")
    assert crypto.decrypt(old) == "secret-token"  # still readable before the move
    assert crypto.rotate_saved_tokens(db) == {"rotated": 1, "unreadable": 0}
    db.refresh(row)
    assert row.token_encrypted != old
    assert crypto.rotate_saved_tokens(db) == {"rotated": 0, "unreadable": 0}  # safe to run again
    monkeypatch.setattr(s, "jwt_secret", "a-completely-different-jwt-secret-on-the-new-server")
    assert crypto.decrypt(row.token_encrypted) == "secret-token"


def test_no_encryption_key_changes_nothing(client, auth, db):
    old = crypto.encrypt("t")
    _add(db, old)
    assert crypto.rotate_saved_tokens(db)["rotated"] == 0
    assert db.scalar(select(BrokerAccount.token_encrypted)) == old


def test_unreadable_tokens_are_left_alone(client, auth, db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "jwt_secret", "x" * 40)
    stranger = crypto.encrypt("t")
    monkeypatch.setattr(s, "jwt_secret", "y" * 40)
    _add(db, stranger)
    monkeypatch.setattr(s, "encryption_key", "z" * 44)
    assert crypto.rotate_saved_tokens(db) == {"rotated": 0, "unreadable": 1}


def test_push_keys_are_derived_and_stable_when_unset(monkeypatch):
    a = derive("same-secret-same-secret-same-secret")
    assert a == derive("same-secret-same-secret-same-secret") and a != derive("other-secret-other-secret-other-xx")
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "")
    st = Settings(environment="production", jwt_secret="same-secret-same-secret-same-secret")
    assert (st.vapid_public_key, st.vapid_private_key) == a
    assert Settings(environment="development", jwt_secret="same-secret-same-secret-same-secret").vapid_public_key == ""
