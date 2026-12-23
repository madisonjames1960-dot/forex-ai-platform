"""Encrypts secrets we must keep (users' broker API tokens) so a database leak alone can't use them.

The key comes from ENCRYPTION_KEY or, if that is empty, is derived from JWT_SECRET. ENCRYPTION_KEY may be a Fernet
key or any long random text (a Fernet key is then derived from it).

Moving to a new key without making users reconnect their broker: set ENCRYPTION_KEY on the server that still has the
old JWT_SECRET. Reading then tries ENCRYPTION_KEY first and the JWT_SECRET key second, new saves use ENCRYPTION_KEY,
and rotate_saved_tokens() (run at start-up) re-saves every token under ENCRYPTION_KEY. After that, any server with
the same ENCRYPTION_KEY can read them, whatever its JWT_SECRET.
"""
import base64
import binascii
import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

log = logging.getLogger(__name__)


class SecretError(Exception):
    pass


def _derive(secret: str, info: bytes) -> Fernet:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"fxai-v1", info=info).derive(secret.encode())
    return Fernet(base64.urlsafe_b64encode(raw))


def _from_encryption_key(value: str) -> Fernet:
    try:
        if len(base64.urlsafe_b64decode(value.encode())) == 32:
            return Fernet(value.encode())
    except (binascii.Error, ValueError):
        pass
    return _derive(value, b"broker-tokens-encryption-key")


def _keys() -> list[Fernet]:
    s = get_settings()
    from_jwt = _derive(s.jwt_secret, b"broker-tokens")
    return [_from_encryption_key(s.encryption_key), from_jwt] if s.encryption_key else [from_jwt]


def _fernet() -> MultiFernet:
    return MultiFernet(_keys())


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise SecretError("A saved broker key can't be read (the server key changed). Connect the account again.")


def rotate_saved_tokens(db) -> dict:
    """Re-save every broker token under ENCRYPTION_KEY. Safe to run again; tokens it can't read are left as they are."""
    if not get_settings().encryption_key:
        return {"rotated": 0, "unreadable": 0, "skipped": "ENCRYPTION_KEY not set"}
    from sqlalchemy import select
    from app.db.models import BrokerAccount
    f, primary = _fernet(), _keys()[0]
    rotated = unreadable = 0
    for row in db.scalars(select(BrokerAccount).execution_options(all_users=True)).all():
        if not row.token_encrypted:
            continue
        try:
            primary.decrypt(row.token_encrypted.encode())
            continue  # already under ENCRYPTION_KEY
        except InvalidToken:
            pass
        try:
            row.token_encrypted = f.rotate(row.token_encrypted.encode()).decode()
            rotated += 1
        except InvalidToken:
            unreadable += 1
    db.commit()
    if rotated or unreadable:
        log.info("broker tokens moved to ENCRYPTION_KEY: %s moved, %s unreadable", rotated, unreadable)
    return {"rotated": rotated, "unreadable": unreadable}
