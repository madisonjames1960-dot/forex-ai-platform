"""Single-owner authentication.

- /setup creates the one owner account. It needs OWNER_SETUP_KEY and only works while no user exists.
- /login returns a short-lived bearer token. Repeated failures lock the email for a while.
"""
import hmac
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import client_ip, get_current_user
from app.core.audit import audit
from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import LoginAttempt, User
from app.db.session import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Used so a login for an unknown email takes the same time as a wrong password. A fixed bcrypt hash
# (cost 12) of a throwaway string, so start-up doesn't spend time making one. It matches no password.
_DUMMY_HASH = "$2b$12$Q6QJp1d1r3xZ0M3cYQe9Ue0x5mWQkqk3nqv2bQ3zJm9yN0s7cV6aK"


class SetupIn(BaseModel):
    setup_key: str
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    role: str


@router.get("/setup-status")
def setup_status(db: Session = Depends(get_db)):
    has_owner = db.scalar(select(func.count(User.id))) > 0
    return {"needs_setup": not has_owner}


@router.post("/setup", response_model=TokenOut, status_code=201)
def setup(body: SetupIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    if db.scalar(select(func.count(User.id))) > 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Owner account already exists. Please sign in.")
    if not s.owner_setup_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Setup is disabled. Set OWNER_SETUP_KEY on the server first.")
    if not hmac.compare_digest(body.setup_key.encode(), s.owner_setup_key.encode()):
        audit(db, "anonymous", "auth.setup_rejected", ip=client_ip(request))
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Setup key is wrong.")
    user = User(name=body.name.strip(), email=body.email.lower(), password_hash=hash_password(body.password), role="owner",
                email_verified_at=datetime.now(timezone.utc))
    db.add(user)
    db.commit()
    audit(db, user.email, "auth.owner_created", ip=client_ip(request))
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    email = body.email.lower()
    ip = client_ip(request)
    since = datetime.now(timezone.utc) - timedelta(minutes=s.login_lockout_minutes)
    failures = db.scalar(
        select(func.count(LoginAttempt.id)).where(
            LoginAttempt.email == email, LoginAttempt.success.is_(False), LoginAttempt.created_at >= since
        )
    )
    if failures >= s.login_max_failures:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many failed attempts. Try again in {s.login_lockout_minutes} minutes.",
        )

    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(body.password, user.password_hash if user else _DUMMY_HASH) and bool(user and user.is_active)
    db.add(LoginAttempt(email=email, ip=ip, success=ok))
    db.commit()
    if not ok:
        audit(db, email, "auth.login_failed", ip=ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Email or password is wrong.")
    audit(db, email, "auth.login", ip=ip)
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return UserOut(id=user.id, name=user.name, email=user.email, role=user.role)


@router.post("/refresh", response_model=TokenOut)
def refresh(user: User = Depends(get_current_user)):
    """Swap a valid sign-in for a fresh one, so an app in regular use never has to sign in again."""
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


@router.post("/sign-out-everywhere", status_code=204)
def sign_out_everywhere(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ends every sign-in on every device (for example after losing a phone)."""
    user.session_version = (user.session_version or 0) + 1
    db.commit()
    audit(db, user.email, "auth.sign_out_everywhere", ip=client_ip(request))
