"""Encrypts secrets we must keep (users' broker API tokens) so a database leak alone can't use them.

The key comes from ENCRYPTION_KEY (a Fernet key) or, if that is empty, is derived from JWT_SECRET.
Changing the key makes saved tokens unreadable: users would need to connect their broker again.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings


class SecretError(Exception):
    pass


def _fernet() -> Fernet:
    s = get_settings()
    if s.encryption_key:
        return Fernet(s.encryption_key.encode())
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"fxai-v1", info=b"broker-tokens").derive(s.jwt_secret.encode())
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise SecretError("A saved broker key can't be read (the server key changed). Connect the account again.")
