"""Users' own broker accounts: OANDA demo (practice) and, when the server allows it, live. Tokens are encrypted."""
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.config import get_settings
from app.core.platform import is_owner
from app.core.tenant import current_user_id
from app.db.models import BrokerAccount
from app.execution.oanda_broker import BrokerError, OandaBroker
from app.trading import state as st

OANDA_ACCOUNT_RE = re.compile(r"^\d{3}-\d{3}-\d{4,12}-\d{3}$")  # e.g. 101-004-1234567-001


class BrokerSetupError(Exception):
    """Safe to show to the user. `status` is the HTTP code to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def check_oanda(b: OandaBroker) -> dict:
    """Reads the account at OANDA. Raises BrokerSetupError with a plain message if it can't be used."""
    try:
        summ = b.summary()
        trades = b.open_trades()
    except BrokerError as e:
        raise BrokerSetupError(f"OANDA didn't accept this: {e}", 502)
    if summ.currency != "USD":
        raise BrokerSetupError(f"This account is in {summ.currency}. The platform needs a USD account for now. "
                               "You can open a USD sub-account in OANDA's Hub.", 409)
    foreign = [t for t in trades if not (t.get("clientExtensions") or {}).get("id", "").startswith("fxai-")]
    return {"currency": summ.currency, "balance": summ.balance, "foreign_trades": len(foreign)}


def connect_oanda(db: Session, environment: str, account_id: str, token: str, label: str) -> tuple[BrokerAccount, dict]:
    account_id, token = account_id.strip(), token.strip()
    if environment == "live" and not get_settings().live_trading_enabled:
        raise BrokerSetupError("Real-money accounts aren't switched on yet. Connect a demo (practice) account.", 403)
    if environment not in ("practice", "live"):
        raise BrokerSetupError("Choose demo or real money.")
    if not OANDA_ACCOUNT_RE.match(account_id):
        raise BrokerSetupError("That doesn't look like an OANDA account number (like 101-004-1234567-001).")
    if not (20 <= len(token) <= 200) or not re.match(r"^[A-Za-z0-9-]+$", token):
        raise BrokerSetupError("That doesn't look like an OANDA API token. Copy it again from OANDA's Hub.")
    try:
        b = OandaBroker(db, token, account_id, environment, allow_live=environment == "live")
    except BrokerError as e:
        raise BrokerSetupError(str(e))
    info = check_oanda(b)
    row = db.scalar(select(BrokerAccount).where(BrokerAccount.kind == "oanda", BrokerAccount.environment == environment,
                                                BrokerAccount.account_id == account_id))
    if row is None:
        row = BrokerAccount(kind="oanda", environment=environment, account_id=account_id)
        db.add(row)
    row.token_encrypted, row.token_hint = crypto.encrypt(token), token[-4:]
    row.label = (label or "").strip()[:80] or f"OANDA {'demo' if environment == 'practice' else 'real'}"
    row.currency, row.checked_at, row.check_error = info["currency"], datetime.now(timezone.utc), None
    db.commit()
    return row, info


def broker_for_account(db: Session, row: BrokerAccount) -> OandaBroker:
    try:
        token = crypto.decrypt(row.token_encrypted)
    except crypto.SecretError as e:
        raise BrokerError(str(e))
    return OandaBroker(db, token, row.account_id, row.environment, allow_live=row.environment == "live")


# Real money starts small: these caps must hold before any new real-money trade opens.
LIVE_MAX_RISK_PER_TRADE_PCT = 0.25
LIVE_MAX_DAILY_LOSS_PCT = 1.0


def live_problem(db: Session) -> str | None:
    """Why NEW real-money trades can't open right now, or None if they can. Open real trades are always
    managed and can always be closed, whatever this says."""
    if not get_settings().live_trading_enabled:
        return "Real-money trading is switched off on this platform."
    if st.system_state(db).live_unlocked_at is None:
        return "Real-money trading is switched off. Turn it on in Settings first."
    rs = st.risk_settings(db)
    if float(rs.risk_per_trade_pct) > LIVE_MAX_RISK_PER_TRADE_PCT or float(rs.max_daily_loss_pct) > LIVE_MAX_DAILY_LOSS_PCT:
        return (f"For real money, set risk per trade to {LIVE_MAX_RISK_PER_TRADE_PCT}% or less and the daily loss "
                f"limit to {LIVE_MAX_DAILY_LOSS_PCT}% or less (Settings, Risk limits).")
    return None


def live_allowed(db: Session) -> bool:
    return live_problem(db) is None


def active_account(db: Session) -> BrokerAccount | None:
    aid = st.system_state(db).broker_account_id
    if aid is None:
        return None
    return db.scalar(select(BrokerAccount).where(BrokerAccount.id == aid))


def current_oanda(db: Session) -> OandaBroker:
    """The OANDA account the signed-in user trades on: their own connected account, or, for the
    platform owner only, the account set on the server (OANDA_API_TOKEN / OANDA_ACCOUNT_ID)."""
    row = active_account(db)
    if row is not None:
        return broker_for_account(db, row)
    if is_owner(db, current_user_id(db)):
        s = get_settings()
        return OandaBroker(db, s.oanda_api_token, s.oanda_account_id, s.oanda_environment)
    raise BrokerError("No OANDA account is connected. Connect yours in Settings.")


def as_dict(row: BrokerAccount, active_id: int | None) -> dict:
    return {"id": row.id, "kind": row.kind, "environment": row.environment, "label": row.label,
            "account_id": row.account_id, "token_hint": f"••••{row.token_hint}", "currency": row.currency,
            "checked_at": row.checked_at.isoformat() if row.checked_at else None, "check_error": row.check_error,
            "active": row.id == active_id}
