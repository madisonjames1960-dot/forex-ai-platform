"""Accounts.

- /setup creates the owner account. It needs OWNER_SETUP_KEY and only works while no user exists.
- /register lets other people sign up while the owner keeps sign-ups open. They confirm their email by a
  link, or, when email is not set up on the server, wait for the owner to approve them on the Admin page.
- /login returns a bearer token. Repeated failures lock the email for a while.
- /forgot and /reset change a password through an emailed link.
"""
import hmac
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import client_ip, get_current_user
from app.auth import tokens
from app.core import email as mail
from app.core.audit import audit
from app.core.platform import platform_settings
from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import AuditLog, LoginAttempt, User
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
    email_verified: bool = True


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class EmailIn(BaseModel):
    email: EmailStr


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=10, max_length=128)


SIGNUPS_PER_IP_PER_HOUR = 5
SIGNUPS_PER_HOUR = 50
RESEND_WAIT = timedelta(minutes=2)
CHECK_EMAIL = "If this email can be used, we've sent a link to it. Check your inbox and spam folder."


@router.get("/setup-status")
def setup_status(db: Session = Depends(get_db)):
    has_owner = db.scalar(select(func.count(User.id))) > 0
    return {"needs_setup": not has_owner, "signups_open": has_owner and platform_settings(db).signups_open,
            "email_ready": mail.ready()}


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
    if user.email_verified_at is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Please confirm your email first. Use the link we sent you."
                            if mail.ready() else "Your account is waiting for the owner's approval.")
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, email, "auth.login", ip=ip)
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return UserOut(id=user.id, name=user.name, email=user.email, role=user.role,
                   email_verified=user.email_verified_at is not None)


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


# ---------------- sign-up, email confirmation, password reset ----------------

def _send_verify(db: Session, user: User) -> None:
    link = f"{mail.app_url()}/verify?token={tokens.issue(db, user, 'verify')}"
    mail.send(user.email, "Confirm your Forex AI account",
              f"Hi {user.name},\n\nConfirm your email to start using Forex AI:\n{link}\n\n"
              "The link works for 48 hours. If you didn't sign up, you can ignore this email.")


def _send_reset(db: Session, user: User) -> None:
    link = f"{mail.app_url()}/reset?token={tokens.issue(db, user, 'reset')}"
    mail.send(user.email, "Reset your Forex AI password",
              f"Hi {user.name},\n\nSet a new password here:\n{link}\n\n"
              "The link works for 1 hour. If you didn't ask for this, you can ignore this email.")


def _recent_signups(db: Session, ip: str | None) -> int:
    q = select(func.count(AuditLog.id)).where(AuditLog.action == "auth.register",
                                              AuditLog.created_at >= datetime.now(timezone.utc) - timedelta(hours=1))
    if ip is not None:
        q = q.where(AuditLog.detail["ip"].as_string() == ip)
    return db.scalar(q) or 0


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    ps = platform_settings(db)
    if db.scalar(select(func.count(User.id))) == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "The platform owner has not set up the app yet.")
    if not ps.signups_open:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign-ups are closed right now.")
    if _recent_signups(db, ip) >= SIGNUPS_PER_IP_PER_HOUR or _recent_signups(db, None) >= SIGNUPS_PER_HOUR:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many sign-ups. Please try again in an hour.")
    email = body.email.lower()
    existing = db.scalar(select(User).where(User.email == email))
    audit(db, "anonymous", "auth.register", ip=ip)
    if existing is not None:
        # Same answer as a new sign-up, so nobody can test which emails have accounts.
        if mail.ready() and existing.email_verified_at is None:
            try:
                _send_verify(db, existing)
            except mail.EmailError:
                pass
        return {"status": "check_email" if mail.ready() else "pending_approval",
                "message": CHECK_EMAIL if mail.ready() else "Thanks. The owner will approve your account soon."}
    if db.scalar(select(func.count(User.id))) >= ps.max_users:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The platform is full right now. Please try again later.")
    user = User(name=body.name.strip(), email=email, password_hash=hash_password(body.password), role="user")
    db.add(user)
    db.commit()
    audit(db, email, "auth.user_created", ip=ip)
    if mail.ready():
        try:
            _send_verify(db, user)
        except mail.EmailError:
            return {"status": "check_email", "message": "Your account is made, but the email didn't send. "
                    "Use 'Send the link again' on the sign-in page."}
        return {"status": "check_email", "message": CHECK_EMAIL}
    return {"status": "pending_approval", "message": "Thanks. The owner will approve your account soon."}


@router.post("/verify", response_model=TokenOut)
def verify(body: TokenIn, db: Session = Depends(get_db)):
    user = tokens.use(db, body.token, "verify")
    if user is None:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is wrong, used or too old. Ask for a new one.")
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(timezone.utc)
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, user.email, "auth.email_verified")
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


@router.post("/resend-verification")
def resend_verification(body: EmailIn, db: Session = Depends(get_db)):
    if not mail.ready():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Email is not set up. The owner approves new accounts.")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user and user.is_active and user.email_verified_at is None:
        last = tokens.last_sent(db, user, "verify")
        if last is None or datetime.now(timezone.utc) - last >= RESEND_WAIT:
            try:
                _send_verify(db, user)
            except mail.EmailError:
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The email didn't send. Please try again later.")
    return {"message": CHECK_EMAIL}


@router.post("/forgot")
def forgot(body: EmailIn, request: Request, db: Session = Depends(get_db)):
    if not mail.ready():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Password reset by email isn't set up yet. Please contact the platform owner.")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user and user.is_active:
        last = tokens.last_sent(db, user, "reset")
        if last is None or datetime.now(timezone.utc) - last >= RESEND_WAIT:
            try:
                _send_reset(db, user)
            except mail.EmailError:
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The email didn't send. Please try again later.")
            audit(db, user.email, "auth.reset_requested", ip=client_ip(request))
    return {"message": CHECK_EMAIL}


@router.post("/reset", response_model=TokenOut)
def reset(body: ResetIn, request: Request, db: Session = Depends(get_db)):
    user = tokens.use(db, body.token, "reset")
    if user is None:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is wrong, used or too old. Ask for a new one.")
    now = datetime.now(timezone.utc)
    user.password_hash = hash_password(body.password)
    user.session_version = (user.session_version or 0) + 1  # every old sign-in stops working
    user.email_verified_at = user.email_verified_at or now  # the link proved they own the email
    user.last_login_at = now
    db.commit()
    audit(db, user.email, "auth.password_reset", ip=client_ip(request))
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))


# ---------------- change password while signed in (no email or SMS code needed) ----------------

class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)


CHANGE_TRIES = 5
CHANGE_WINDOW = timedelta(minutes=15)


def password_problem(new: str, user: User) -> str | None:
    """Same minimum as sign-up (10+ characters) plus a few common-sense rules."""
    low = new.lower()
    if len(new) < 10:
        return "Use at least 10 characters."
    if len(set(new)) < 5:
        return "Use a less repetitive password."
    if user.email and user.email.split("@")[0].lower() in low:
        return "Don't use your email name in the password."
    if low in {"password123", "1234567890", "qwertyuiop", "forexai123", "password1234"}:
        return "This password is too common."
    return None


@router.post("/change-password", response_model=TokenOut)
def change_password(body: ChangePasswordIn, request: Request, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Signed-in users change their password with their current one. Every other device is signed out;
    this device gets a fresh sign-in. 5 wrong current passwords per 15 minutes, then wait."""
    since = datetime.now(timezone.utc) - CHANGE_WINDOW
    fails = db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "auth.password_change_failed", AuditLog.actor == user.email, AuditLog.created_at >= since)) or 0
    if fails >= CHANGE_TRIES:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong tries. Wait 15 minutes and try again.")
    if not verify_password(body.current_password, user.password_hash):
        audit(db, user.email, "auth.password_change_failed", ip=client_ip(request))
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Your current password is not correct.")
    if body.new_password != body.confirm_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The new passwords don't match.")
    if verify_password(body.new_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The new password must be different from the current one.")
    problem = password_problem(body.new_password, user)
    if problem:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, problem)
    user.password_hash = hash_password(body.new_password)
    user.session_version = (user.session_version or 0) + 1  # sign out every other device
    db.commit()
    audit(db, user.email, "auth.password_changed", ip=client_ip(request))
    return TokenOut(access_token=create_access_token(user.id, user.session_version or 0))
