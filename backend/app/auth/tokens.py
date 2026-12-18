"""One-time email links. Only a SHA-256 hash of each token is stored, so a database leak can't use them."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import AuthToken, User

LIFETIME = {"verify": timedelta(hours=48), "reset": timedelta(hours=1)}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db: Session, user: User, purpose: str) -> str:
    now = datetime.now(timezone.utc)
    db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == purpose,
                                       AuthToken.used_at.is_(None)).values(used_at=now))  # older links stop working
    token = secrets.token_urlsafe(32)
    db.add(AuthToken(user_id=user.id, purpose=purpose, token_hash=_hash(token), expires_at=now + LIFETIME[purpose]))
    db.commit()
    return token


def last_sent(db: Session, user: User, purpose: str) -> datetime | None:
    return db.scalar(select(AuthToken.created_at).where(AuthToken.user_id == user.id, AuthToken.purpose == purpose)
                     .order_by(AuthToken.created_at.desc()).limit(1))


def use(db: Session, token: str, purpose: str) -> User | None:
    """Returns the user and marks the link used, or None if it is wrong, used or expired."""
    now = datetime.now(timezone.utc)
    row = db.scalar(select(AuthToken).where(AuthToken.token_hash == _hash(token), AuthToken.purpose == purpose)
                    .with_for_update())
    if row is None or row.used_at is not None or row.expires_at < now:
        return None
    row.used_at = now
    user = db.get(User, row.user_id)
    return user if user and user.is_active else None
