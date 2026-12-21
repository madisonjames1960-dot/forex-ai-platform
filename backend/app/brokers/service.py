"""Users' own broker accounts: OANDA, Capital.com, cTrader and MetaTrader 4/5 (through MetaApi), demo (practice) and, when
the server allows it, real money (live). Tokens are encrypted."""
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

import jwt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.config import get_settings
from app.core.platform import is_owner
from app.core.tenant import current_user_id
from app.db.models import BrokerAccount
from app.execution.oanda_broker import BrokerError, BrokerRejected, OandaBroker, RealBroker
from app.trading import state as st

OANDA_ACCOUNT_RE = re.compile(r"^\d{3}-\d{3}-\d{4,12}-\d{3}$")  # e.g. 101-004-1234567-001

KINDS = ("oanda", "ctrader", "metaapi", "capital", "exness")
TITLES = {"oanda": "OANDA", "ctrader": "cTrader", "metaapi": "MetaTrader", "capital": "Capital.com", "exness": "Exness"}
SIMULATED = ("paper", "signals")  # nothing is sent to a broker
BROKER_NAMES = set(SIMULATED) | {f"{k}_{e}" for k in KINDS for e in ("practice", "live")}


def broker_name(kind: str, environment: str) -> str:
    return f"{kind}_{environment}"


def kind_of(name: str) -> str | None:
    return name.rsplit("_", 1)[0] if name in BROKER_NAMES and name not in SIMULATED else None


def is_real(name: str) -> bool:
    return name in BROKER_NAMES and name not in SIMULATED


def is_live(name: str) -> bool:
    return is_real(name) and name.endswith("_live")


def label_for(name: str) -> str:
    if not is_real(name):
        return "Paper trading: all fills are SIMULATED at live prices. No real money is involved."
    title = TITLES[kind_of(name)]
    return (f"{title} REAL-MONEY account: orders use real money." if is_live(name)
            else f"{title} DEMO account: real demo orders at the broker, no real money.")


def kinds_available() -> dict:
    s = get_settings()
    # OANDA and Capital.com need nothing from the platform: each user brings their own API key.
    return {"oanda": True, "capital": True, "exness": True, "metaapi": bool(s.metaapi_token),
            "ctrader": bool(s.ctrader_client_id and s.ctrader_client_secret)}


class BrokerSetupError(Exception):
    """Safe to show to the user. `status` is the HTTP code to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def check_account(b: RealBroker) -> dict:
    """Reads the account at the broker. Raises BrokerSetupError with a plain message if it can't be used."""
    try:
        summ = b.summary()
        trades = b.open_trades()
    except BrokerError as e:
        raise BrokerSetupError(f"{b.title} didn't accept this: {e}", 502)
    if summ.currency != "USD":
        hint = " You can open a USD sub-account in OANDA's Hub." if b.title == "OANDA" else " Open a USD account at your broker."
        raise BrokerSetupError(f"This account is in {summ.currency or 'an unknown currency'}. "
                               f"The platform needs a USD account for now.{hint}", 409)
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
    info = check_account(b)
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


check_oanda = check_account  # older name


def broker_for_account(db: Session, row: BrokerAccount) -> RealBroker:
    try:
        token = crypto.decrypt(row.token_encrypted)
    except crypto.SecretError as e:
        raise BrokerError(str(e))
    live = row.environment == "live"
    if row.kind == "capital":
        from app.execution.capital_broker import CapitalBroker
        try:
            creds = json.loads(token)
        except ValueError:
            raise BrokerError("Saved Capital.com details can't be read. Connect the account again.")
        return CapitalBroker(db, creds, row.account_id, row.environment, allow_live=live)
    if row.kind == "exness":
        from app.execution.exness_broker import ExnessBroker
        try:
            creds = json.loads(token)
        except ValueError:
            raise BrokerError("Saved Exness details can't be read. Connect the account again.")
        return ExnessBroker(db, creds | {"access_point": (row.extra or {}).get("access_point")}, row.account_id,
                            row.environment, allow_live=live)
    if row.kind == "metaapi":
        from app.execution.metaapi_broker import MetaApiBroker
        x = row.extra or {}
        return MetaApiBroker(db, get_settings().metaapi_token, row.account_id, x.get("region", ""), row.environment,
                             suffix=x.get("suffix", ""), allow_live=live)
    if row.kind == "ctrader":
        from app.execution.ctrader_broker import CTraderBroker
        s = get_settings()
        return CTraderBroker(db, json.loads(token), row.account_id, row.environment, s.ctrader_client_id,
                             s.ctrader_client_secret, save_tokens=lambda old, new: _save_ctrader_tokens(db, old, new),
                             allow_live=live)
    return OandaBroker(db, token, row.account_id, row.environment, allow_live=live)


# ---------------- Capital.com (the user's own API key) ----------------

CAPITAL_KEY_RE = re.compile(r"^[A-Za-z0-9]{8,64}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$")


def connect_capital(db: Session, environment: str, identifier: str, api_key: str, password: str, account_id: str,
                    label: str, broker_factory=None) -> tuple[BrokerAccount, dict]:
    """Adds the user's Capital.com account. The login email, API key and the API key's own password are stored
    encrypted (Capital.com sessions last 10 minutes, so the platform signs in again by itself)."""
    from app.execution.capital_broker import CapitalBroker
    if environment == "live" and not get_settings().live_trading_enabled:
        raise BrokerSetupError("Real-money accounts aren't switched on yet. Connect a demo account.", 403)
    if environment not in ("practice", "live"):
        raise BrokerSetupError("Choose demo or real money.")
    identifier, api_key, account_id = identifier.strip(), api_key.strip(), (account_id or "").strip()
    if not EMAIL_RE.match(identifier):
        raise BrokerSetupError("Type the email you sign in to Capital.com with.")
    if not CAPITAL_KEY_RE.match(api_key):
        raise BrokerSetupError("That doesn't look like a Capital.com API key. Copy it again from Settings, API integrations.")
    if not (1 <= len(password) <= 100):
        raise BrokerSetupError("Type the password you set for this API key (not always your sign-in password).")
    if account_id and not re.match(r"^[0-9]{3,30}$", account_id):
        raise BrokerSetupError("The account ID is a number. Leave it empty to use your main account.")
    creds = {"identifier": identifier, "api_key": api_key, "password": password}
    make = broker_factory or (lambda c, a: CapitalBroker(db, c, a, environment, allow_live=environment == "live"))
    try:
        body = make(creds, account_id).session_info()
    except BrokerError as e:
        raise BrokerSetupError(str(e), 400)
    accounts = body.get("accounts") or []
    if account_id and accounts and account_id not in {str(a.get("accountId")) for a in accounts}:
        raise BrokerSetupError("That account ID isn't on this Capital.com login. Leave it empty to use your main account.")
    account_id = account_id or str(body.get("currentAccountId") or "")
    if not account_id:
        raise BrokerSetupError("Capital.com didn't say which account to use. Type the account ID.", 502)
    try:
        info = check_account(make(creds, account_id))
    except BrokerError as e:
        raise BrokerSetupError(str(e), 502)
    row = db.scalar(select(BrokerAccount).where(BrokerAccount.kind == "capital", BrokerAccount.environment == environment,
                                                BrokerAccount.account_id == account_id))
    if row is None:
        row = BrokerAccount(kind="capital", environment=environment, account_id=account_id)
        db.add(row)
    row.token_encrypted, row.token_hint = crypto.encrypt(json.dumps(creds)), api_key[-4:]
    row.extra = {"email_hint": identifier.split("@")[0][:2] + "…@" + identifier.split("@")[1]}
    row.label = (label or "").strip()[:80] or f"Capital.com {'demo' if environment == 'practice' else 'real'}"
    row.currency, row.checked_at, row.check_error = info["currency"], datetime.now(timezone.utc), None
    db.commit()
    return row, info


# ---------------- Exness (official Exness Trader API, the user's own key) ----------------

def connect_exness(db: Session, environment: str, account_id: str, api_key: str, private_key: str, gateway: str,
                   label: str, broker_factory=None) -> tuple[BrokerAccount, dict]:
    """Adds the user's Exness trading account. The API key id and Ed25519 private key are stored encrypted.
    Exness's API doesn't say whether an account is demo or real, so the user's choice is recorded as given."""
    from app.execution.exness_broker import DEFAULT_GATEWAY, ExnessBroker, load_key, safe_origin
    if environment == "live" and not get_settings().live_trading_enabled:
        raise BrokerSetupError("Real-money accounts aren't switched on yet. Connect a demo account.", 403)
    if environment not in ("practice", "live"):
        raise BrokerSetupError("Choose demo or real money.")
    account_id, api_key, private_key = account_id.strip(), api_key.strip(), private_key.strip()
    if not re.fullmatch(r"[0-9]{3,20}", account_id):
        raise BrokerSetupError("The Exness trading account number is digits only.")
    if not (5 <= len(api_key) <= 200) or any(ord(c) < 33 or ord(c) > 126 for c in api_key):
        raise BrokerSetupError("That doesn't look like an Exness API key id. Copy it again from Key Management.")
    try:
        load_key(private_key)
        gateway = safe_origin(gateway or DEFAULT_GATEWAY)
    except BrokerError as e:
        raise BrokerSetupError(str(e))
    creds = {"api_key": api_key, "private_key": private_key, "gateway": gateway}
    make = broker_factory or (lambda c: ExnessBroker(db, c, account_id, environment, allow_live=environment == "live"))
    try:
        b = make(creds)
        access_point = b.host(refresh=True)
    except BrokerError as e:
        raise BrokerSetupError(f"Exness didn't accept this: {e}", 502)
    info = check_account(b)
    row = db.scalar(select(BrokerAccount).where(BrokerAccount.kind == "exness", BrokerAccount.environment == environment,
                                                BrokerAccount.account_id == account_id))
    if row is None:
        row = BrokerAccount(kind="exness", environment=environment, account_id=account_id)
        db.add(row)
    row.token_encrypted, row.token_hint = crypto.encrypt(json.dumps(creds)), api_key[-4:]
    row.extra = {"access_point": access_point, "gateway": gateway}
    row.label = (label or "").strip()[:80] or f"Exness {'demo' if environment == 'practice' else 'real'}"
    row.currency, row.checked_at, row.check_error = info["currency"], datetime.now(timezone.utc), None
    db.commit()
    return row, info


# ---------------- MetaTrader 4/5 (MetaApi) ----------------

SERVER_RE = re.compile(r"^[A-Za-z0-9 ._()-]{2,80}$")


def connect_metaapi(db: Session, environment: str, login: str, password: str, server: str, platform: str,
                    label: str, provisioning=None, broker_factory=None) -> tuple[BrokerAccount, dict]:
    """Adds the user's MT4/MT5 account to the owner's MetaApi. The MT password goes to MetaApi only and is
    never stored here."""
    from app.execution.metaapi_broker import MetaApiBroker, MetaApiProvisioning
    cfg = get_settings()
    if not cfg.metaapi_token:
        raise BrokerSetupError("MetaTrader accounts aren't set up on this platform yet.", 403)
    if environment == "live" and not cfg.live_trading_enabled:
        raise BrokerSetupError("Real-money accounts aren't switched on yet. Connect a demo account.", 403)
    if environment not in ("practice", "live") or platform not in ("mt4", "mt5"):
        raise BrokerSetupError("Choose demo or real money, and MT4 or MT5.")
    login, server = login.strip(), server.strip()
    if not re.match(r"^\d{3,20}$", login):
        raise BrokerSetupError("The MetaTrader login is the account number (digits only).")
    if not SERVER_RE.match(server):
        raise BrokerSetupError("Type the server name exactly as MetaTrader shows it (like ICMarketsSC-Demo).")
    if not (1 <= len(password) <= 100):
        raise BrokerSetupError("Type the account's password.")
    total = db.scalar(select(func.count(BrokerAccount.id)).where(BrokerAccount.kind == "metaapi")
                      .execution_options(all_users=True)) or 0
    if total >= cfg.metaapi_max_accounts:
        raise BrokerSetupError("The platform has no free MetaTrader places left (each one costs the owner at MetaApi). "
                               "Ask the owner.", 409)
    prov = provisioning or MetaApiProvisioning(cfg.metaapi_token)
    try:
        acct = prov.create(login=login, password=password, server=server, platform=platform,
                           name=f"fxai user {current_user_id(db)} {login}", key=str(current_user_id(db)))
    except BrokerRejected as e:
        raise BrokerSetupError(str(e), 400)
    except BrokerError as e:
        raise BrokerSetupError(str(e), 502)
    meta_id = str(acct.get("id") or "")
    if not re.match(r"^[A-Za-z0-9-]{8,60}$", meta_id):
        raise BrokerSetupError("MetaApi gave an unexpected answer. Try again.", 502)
    region = acct.get("region")
    if not region:  # the create answer may leave it out: ask MetaApi where it put the account
        try:
            region = prov.get(meta_id).get("region")
        except BrokerError:
            region = None
    region = region or "new-york"
    row = db.scalar(select(BrokerAccount).where(BrokerAccount.kind == "metaapi", BrokerAccount.account_id == meta_id))
    if row is None:
        row = BrokerAccount(kind="metaapi", environment=environment, account_id=meta_id)
        db.add(row)
    row.environment = environment
    row.token_encrypted, row.token_hint = crypto.encrypt(""), ""
    row.extra = {"region": region, "login": login, "server": server, "platform": platform, "suffix": ""}
    row.label = (label or "").strip()[:80] or f"{platform.upper()} {login}"
    row.checked_at, row.check_error = None, "Connecting to your broker. This can take a minute or two. Press Check after that."
    db.commit()
    # MetaApi needs a little while to connect to the broker. Try once now; if not ready, the user presses Check.
    info = {"currency": None, "balance": None, "foreign_trades": 0, "connecting": True}
    try:
        b = (broker_factory or broker_for_account)(db, row)
        info = finish_metaapi_check(row, b) | {"connecting": False}
    except (BrokerError, BrokerSetupError):
        pass
    db.commit()
    return row, info


def finish_metaapi_check(row: BrokerAccount, b) -> dict:
    """Reads the account; on the first success finds the broker's symbol ending (like EURUSD.r)."""
    info = check_account(b)
    x = dict(row.extra or {})
    if "suffix_checked" not in x:
        x["suffix"], x["suffix_checked"] = _find_suffix(b), True
        b.suffix = x["suffix"]
        row.extra = x
    row.currency, row.checked_at, row.check_error = info["currency"], datetime.now(timezone.utc), None
    return info


def _find_suffix(b) -> str:
    try:
        names = b._get("/symbols")
    except BrokerError:
        return ""
    names = [n if isinstance(n, str) else n.get("symbol", "") for n in names or []]
    if "EURUSD" in names:
        return ""
    cands = sorted((n[6:] for n in names if n.startswith("EURUSD") and len(n) <= 12), key=len)
    return cands[0] if cands else ""


def remove_metaapi(row: BrokerAccount, provisioning=None) -> None:
    from app.execution.metaapi_broker import MetaApiProvisioning
    (provisioning or MetaApiProvisioning(get_settings().metaapi_token)).remove(row.account_id)


# ---------------- cTrader (Spotware Open API) ----------------

def ctrader_redirect_uri() -> str:
    s = get_settings()
    if s.ctrader_redirect_uri:
        return s.ctrader_redirect_uri.strip()
    from app.core.email import app_url
    return f"{app_url()}/settings"


def ctrader_start(user_id: int) -> str:
    """The cTrader page where the user signs in and picks which accounts this app may trade."""
    s = get_settings()
    if not kinds_available()["ctrader"]:
        raise BrokerSetupError("cTrader isn't set up on this platform yet.", 403)
    state = jwt.encode({"sub": str(user_id), "typ": "ctrader", "n": secrets.token_hex(8),
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=15)}, s.jwt_secret, algorithm="HS256")
    from urllib.parse import urlencode
    from app.execution.ctrader_broker import AUTH_URL
    return AUTH_URL + "?" + urlencode({"client_id": s.ctrader_client_id, "redirect_uri": ctrader_redirect_uri(),
                                       "scope": "trading", "product": "web", "state": state})


def ctrader_finish(db: Session, user_id: int, code: str, state: str, http_transport=None,
                   transport_factory=None) -> tuple[list[BrokerAccount], list[str]]:
    """After the user approved at cTrader: swap the code for tokens and save each account they allowed."""
    from app.execution.ctrader_broker import exchange_code, list_accounts
    s = get_settings()
    if not kinds_available()["ctrader"]:
        raise BrokerSetupError("cTrader isn't set up on this platform yet.", 403)
    try:
        data = jwt.decode(state, s.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise BrokerSetupError("This cTrader link has expired. Press Connect cTrader again.", 400)
    if data.get("typ") != "ctrader" or data.get("sub") != str(user_id):
        raise BrokerSetupError("This cTrader link was started by another account. Press Connect cTrader again.", 400)
    if not re.match(r"^[A-Za-z0-9._~-]{4,400}$", code or ""):
        raise BrokerSetupError("cTrader sent back no code. Press Connect cTrader again.", 400)
    try:
        tokens = exchange_code(code, ctrader_redirect_uri(), s.ctrader_client_id, s.ctrader_client_secret, http_transport)
        accounts = list_accounts(tokens["access"], s.ctrader_client_id, s.ctrader_client_secret, transport_factory)
    except BrokerError as e:
        raise BrokerSetupError(str(e), 502)
    tokens["grant"] = secrets.token_hex(8)
    saved, skipped = [], []
    for a in accounts:
        live = bool(a.get("isLive"))
        aid = str(a.get("ctidTraderAccountId") or "")
        login = str(a.get("traderLogin") or aid)
        if not aid.isdigit():
            continue
        if live and not s.live_trading_enabled:
            skipped.append(f"{login} (real money is switched off on this platform)")
            continue
        env = "live" if live else "practice"
        row = db.scalar(select(BrokerAccount).where(BrokerAccount.kind == "ctrader", BrokerAccount.environment == env,
                                                    BrokerAccount.account_id == aid))
        if row is None:
            row = BrokerAccount(kind="ctrader", environment=env, account_id=aid)
            db.add(row)
        row.token_encrypted, row.token_hint = crypto.encrypt(json.dumps(tokens)), ""
        row.extra = {"login": login, "broker": str(a.get("brokerTitleShort") or "")[:40]}
        row.label = row.label or f"cTrader {'real' if live else 'demo'} {login}"
        row.checked_at, row.check_error = None, None
        saved.append(row)
    if not saved and not skipped:
        raise BrokerSetupError("cTrader didn't give access to any account. Tick at least one account on cTrader's page.", 400)
    db.commit()
    return saved, skipped


def _save_ctrader_tokens(db: Session, old: dict, new: dict) -> None:
    """cTrader replaces the refresh token on every refresh. Save the new pair on every account of this grant
    at once, or the other accounts would hold a dead token."""
    for row in db.scalars(select(BrokerAccount).where(BrokerAccount.kind == "ctrader")).all():
        try:
            t = json.loads(crypto.decrypt(row.token_encrypted))
        except (crypto.SecretError, ValueError):
            continue
        if t.get("grant") == old.get("grant") or t.get("refresh") == old.get("refresh"):
            row.token_encrypted = crypto.encrypt(json.dumps(new))
    db.commit()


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


def price_account(db: Session) -> BrokerAccount | None:
    """For paper trading and Signals: a connected account whose prices can fill gaps in the platform's own price feed (gold or
    silver, for example). Prices only: nothing is ever sent to it. Demo accounts first."""
    rows = db.scalars(select(BrokerAccount).where(BrokerAccount.kind.in_(("capital", "metaapi", "exness")))
                      .order_by(BrokerAccount.environment.desc(), BrokerAccount.id)).all()  # 'practice' before 'live'
    ok = [r for r in rows if not r.check_error]
    return (ok or rows or [None])[0]


def current_broker(db: Session) -> RealBroker:
    """The broker account the signed-in user trades on: their own connected account, or, for the
    platform owner only, the OANDA account set on the server (OANDA_API_TOKEN / OANDA_ACCOUNT_ID)."""
    row = active_account(db)
    if row is not None:
        return broker_for_account(db, row)
    if st.system_state(db).broker == "oanda_practice" and is_owner(db, current_user_id(db)):
        s = get_settings()
        return OandaBroker(db, s.oanda_api_token, s.oanda_account_id, s.oanda_environment)
    raise BrokerError("No broker account is connected. Connect yours in Settings.")


current_oanda = current_broker  # older name


def as_dict(row: BrokerAccount, active_id: int | None) -> dict:
    x = row.extra or {}
    shown = x.get("login") or row.account_id
    detail = (f"{x.get('platform', '').upper()} · {x.get('server', '')}" if row.kind == "metaapi"
              else f"{x.get('email_hint', '')} · API key ••••{row.token_hint}" if row.kind == "capital"
              else f"Exness API key ••••{row.token_hint}" if row.kind == "exness"
              else x.get("broker", "") if row.kind == "ctrader" else f"token ••••{row.token_hint}")
    return {"id": row.id, "kind": row.kind, "title": TITLES.get(row.kind, row.kind), "environment": row.environment,
            "label": row.label, "account_id": shown, "detail": detail,
            "broker": broker_name(row.kind, row.environment),
            "token_hint": f"••••{row.token_hint}" if row.token_hint else "", "currency": row.currency,
            "checked_at": row.checked_at.isoformat() if row.checked_at else None, "check_error": row.check_error,
            "active": row.id == active_id}
