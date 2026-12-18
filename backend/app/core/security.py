from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import get_settings

ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_access_token(user_id: int, session_version: int = 0) -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "ver": int(session_version), "iat": now,
               "exp": now + timedelta(hours=s.jwt_expiry_hours), "typ": "access"}
    return jwt.encode(payload, s.jwt_secret, algorithm=ALGORITHM)


def decode_access_token(token: str) -> tuple[int, int] | None:
    """(user id, session version) for a valid, unexpired sign-in; None otherwise."""
    try:
        data = jwt.decode(token, get_settings().jwt_secret, algorithms=[ALGORITHM])
        if data.get("typ") != "access":
            return None
        return int(data["sub"]), int(data.get("ver", 0))
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None
