"""App settings, loaded from environment variables (or a .env file in development)."""
import os
from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"  # development | staging | production
    database_url: str = Field(..., description="PostgreSQL URL, e.g. postgresql+psycopg://user:pass@host/db")

    # Auth
    jwt_secret: str = Field(..., min_length=32)
    # How long a sign-in lasts. The app renews it about once a day while it is used, so the owner
    # signs in once and stays signed in unless the app goes unused for this long.
    jwt_expiry_hours: int = 24 * 30
    # Needed once, to create the single owner account. Remove it from the host after setup.
    owner_setup_key: str = ""

    # CORS: comma-separated list of allowed frontend origins
    frontend_origins: str = "http://localhost:3000"

    # Market data provider (OANDA v20). Empty = not connected; the app says so, it never invents data.
    oanda_api_token: str = ""
    oanda_account_id: str = ""
    oanda_environment: str = "practice"  # practice | live
    # Real-money trading for users' own OANDA live accounts. Off unless the owner sets LIVE_TRADING_ENABLED=true.
    live_trading_enabled: bool = False
    # MetaTrader 4/5 accounts through MetaApi (metaapi.cloud, paid per account). Empty = option hidden.
    metaapi_token: str = ""
    metaapi_max_accounts: int = 1  # MetaTrader accounts allowed on the whole platform (each one costs at MetaApi)
    # cTrader accounts through Spotware's Open API. Both empty = option hidden.
    ctrader_client_id: str = ""
    ctrader_client_secret: str = ""
    ctrader_redirect_uri: str = ""  # empty = <APP_URL>/settings; must match the app's redirect URI at Spotware

    # Economic calendar. "forexfactory" (default): free weekly feed, no key. "financecalendar": needs
    # FINANCE_CALENDAR_API_KEY (Free Developer plan: 10 calls/day, 100/month, today..+6 days). "none": off.
    calendar_provider: str = "forexfactory"
    ff_refresh_hours: float = 3.0  # gentle on a free feed; the week's list rarely changes
    ff_daily_limit: int = 24
    ff_relay_url: str = ""  # optional second address for the same weekly feed (the website's /feeds/ff-week.json)
    calendar_stale_hours: float = 26.0  # older than this, news risk counts as unknown (trades blocked)
    finance_calendar_api_key: str = ""
    calendar_refresh_hours: float = 20.0
    calendar_daily_limit: int = 10
    calendar_monthly_limit: int = 95  # stay a little under the provider's 100
    calendar_retry_minutes: int = 60  # wait after a failed refresh so errors don't burn the free budget

    # Trading-condition checks (Phase 2 analysis; the risk engine in Phase 4 enforces its own limits)
    event_block_minutes: int = 30
    analysis_cache_seconds: float = 60.0
    display_cache_seconds: float = 300.0  # scan, Market Intelligence and briefing screens share results this long

    # AI (Google Gemini). Key stays on the server; it is never sent to the browser or written to logs.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    ai_daily_call_limit: int = 200  # our own cap, below the free tier, so the platform never runs into quota errors
    ai_timeout_seconds: float = 40.0

    # Web Push (phone alerts). Generate once with: python -m app.notify.vapid
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:owner@example.com"

    # Paper trading: slippage added to every simulated fill (pips)
    paper_slippage_pips: float = 0.5

    # Run the background job worker as a thread inside the API (only for an always-on server).
    # On Vercel (serverless) this is off: jobs run in short slices from /api/cron/tick and /api/jobs/work.
    run_worker: bool = Field(default_factory=lambda: not bool(os.environ.get("VERCEL")))
    # Secret the scheduler (cron-job.org) sends to /api/cron/tick. Empty = tick endpoint disabled.
    cron_secret: str = ""
    # Whether /api/cron/tick also works queued Lab jobs (history downloads, backtests) after the trading cycles.
    # Off by default: on the free host those slices used most of the monthly processing time. Lab jobs then run
    # only while the Lab page is open (it calls /api/jobs/work). Set CRON_RUNS_LAB_JOBS=true to turn it back on.
    cron_runs_lab_jobs: bool = False
    # Whether each trading cycle also refreshes the opportunity watchlist (every strategy on every pair). Off by
    # default: it explains setups only, places nothing, and used most of each run's processing time. The
    # Watchlist page's "Scan now" button still refreshes it. Set CYCLE_RUNS_WATCHLIST=true to turn it back on.
    cycle_runs_watchlist: bool = False
    # Apply database migrations automatically at startup (safe: uses a Postgres advisory lock).
    auto_migrate: bool = True

    # Data quality
    price_stale_seconds: int = 30
    price_cache_seconds: float = 2.0

    # Email (sign-up confirmation, password reset) through Resend. Empty key = no emails: new users then
    # wait for the owner to approve them on the Admin page, and password reset is not offered.
    resend_api_key: str = ""
    email_from: str = "Forex AI <no-reply@forexai.site>"
    # Website address used in email links. Empty = the first address in FRONTEND_ORIGINS.
    app_url: str = ""
    # Owner's Start/Stop switch (Admin page): minutes between the server's own trading rounds while it is on, and
    # the server's public address for its keep-awake request (Render sets RENDER_EXTERNAL_URL itself).
    auto_run_minutes: float = 5.0
    # The owner's approval for automatic trading (each person's Start/Stop switch and the outside timer). Off: trading
    # is manual, so a cycle runs only when someone asks for it on the site. Turn on with AUTO_TRADING_ALLOWED=true.
    auto_trading_allowed: bool = False
    public_base_url: str = ""

    # Fernet key for saved broker API tokens. Empty = derived from JWT_SECRET.
    encryption_key: str = ""

    # Login protection
    login_max_failures: int = 5
    login_lockout_minutes: int = 15

    @model_validator(mode="after")
    def _derive_push_keys(self):
        # No VAPID keys set: derive a fixed pair from JWT_SECRET, so phone alerts work without copying keys around.
        if (self.environment != "development" and not self.vapid_public_key and not self.vapid_private_key
                and self.jwt_secret):
            from app.notify.vapid import derive
            self.vapid_public_key, self.vapid_private_key = derive(self.jwt_secret)
        return self

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, v: str) -> str:
        # Neon/Render give postgres:// or postgresql:// URLs; SQLAlchemy needs the psycopg driver name.
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    @field_validator("oanda_environment")
    @classmethod
    def _check_env(cls, v: str) -> str:
        if v not in ("practice", "live"):
            raise ValueError("OANDA_ENVIRONMENT must be 'practice' or 'live'")
        return v

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def oanda_configured(self) -> bool:
        return bool(self.oanda_api_token and self.oanda_account_id)


@lru_cache
def get_settings() -> Settings:
    return Settings()
