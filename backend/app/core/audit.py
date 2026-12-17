from sqlalchemy.orm import Session

from app.db.models import AuditLog


def audit(db: Session, actor: str, action: str, **detail) -> None:
    """Write an audit entry. Never pass secrets (tokens, passwords) in detail."""
    db.add(AuditLog(actor=actor, action=action, detail=detail))
    db.commit()
