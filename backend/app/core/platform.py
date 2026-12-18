"""Platform-wide settings (one row), changed only by the owner on the Admin page."""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import PlatformSettings, User


def platform_settings(db: Session) -> PlatformSettings:
    row = db.scalar(select(PlatformSettings).where(PlatformSettings.id == 1))
    if row is None:
        db.add(PlatformSettings(id=1, signups_open=True, ai_user_daily_limit=30, max_users=200))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        row = db.scalar(select(PlatformSettings).where(PlatformSettings.id == 1))
    return row


def is_owner(db: Session, user_id: int | None) -> bool:
    if user_id is None:
        return False
    return db.scalar(select(User.role).where(User.id == user_id)) == "owner"
