"""Database tables for Phase 1. Later phases add trades, signals, journal, etc. via new migrations."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenant import Owned
from app.db.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="owner")  # owner (runs the platform) | user
    # Set when the person clicks the link in the sign-up email. Unverified accounts cannot sign in.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Raised by "Sign out on all devices": every sign-in made before it stops working at once.
    session_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    ip: Mapped[str] = mapped_column(String(64))
    success: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor: Mapped[str] = mapped_column(String(255))  # user email or "system"
    action: Mapped[str] = mapped_column(String(80), index=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class SystemState(Owned, Base):
    """One row per user: their operating mode, broker choice and kill switch."""
    __tablename__ = "system_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mode: Mapped[str] = mapped_column(String(20), default="analysis_only")  # analysis_only | paper | live
    new_trades_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    emergency_stop: Mapped[bool] = mapped_column(Boolean, default=False)
    # "Ask me first" (started by "I want to trade today"): until this time, trades become ideas to approve, never orders.
    ask_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Automatic trading: off = every trade (paper included) waits for the owner's Approve, 24/7. Only the owner's own
    # confirmed switch turns it on; no timer, strategy, scheduler or AI command can.
    auto_approve: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    auto_approve_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    runner_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # This user's own Start/Stop switch: while on, the server runs this user's trading cycle every few minutes by
    # itself, even with the site closed. Only this user can change it.
    auto_run_on: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    auto_run_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    runner_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    broker: Mapped[str] = mapped_column(String(20), default="paper", server_default="paper")  # paper | <oanda|ctrader|metaapi>_<practice|live>
    # The user's saved broker connection used when broker is not "paper" (None = the owner's server settings).
    broker_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Real-money trading for this user: set only through the unlock steps on Settings, cleared by any lock.
    live_unlocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Phase E: the user's own choice to let real money trade a Lab-passed strategy before its edge is proven
    # (trade plan "PRACTICE ONLY"). Needs password + typed phrase; never set by the AI; a plan with no unseen-data
    # results is still refused.
    real_unproven_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    broker_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    broker_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconcile_issues: Mapped[list | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (Index("uq_system_state_user", "user_id", unique=True),)


class Candle(Base):
    """Validated OHLC candles from the data provider (mid prices)."""
    __tablename__ = "candles"
    instrument: Mapped[str] = mapped_column(String(16), primary_key=True)
    granularity: Mapped[str] = mapped_column(String(8), primary_key=True)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Numeric(18, 8))
    high: Mapped[float] = mapped_column(Numeric(18, 8))
    low: Mapped[float] = mapped_column(Numeric(18, 8))
    close: Mapped[float] = mapped_column(Numeric(18, 8))
    volume: Mapped[int] = mapped_column(Integer)  # provider tick count, NOT global FX volume
    spread: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)  # ask-bid at candle open, if known
    complete: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(20))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_candles_lookup", "instrument", "granularity", time.desc()),)


class DataQualityEvent(Base):
    __tablename__ = "data_quality_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument: Mapped[str] = mapped_column(String(16), index=True)
    granularity: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(40))  # gap | duplicate | bad_ohlc | out_of_order
    detail: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class EconomicEvent(Base):
    """Scheduled economic releases. Times are stored in UTC."""
    __tablename__ = "economic_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    external_id: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(255))
    country: Mapped[str] = mapped_column(String(8))
    currency: Mapped[str] = mapped_column(String(8), index=True)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    impact: Mapped[str] = mapped_column(String(10))  # high | medium | low
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    # As text exactly as the source gives them; None when the source doesn't (the free Forex Factory feed
    # has forecast and previous, but never the actual result).
    forecast: Mapped[str | None] = mapped_column(String(30), nullable=True)
    previous: Mapped[str | None] = mapped_column(String(30), nullable=True)
    actual: Mapped[str | None] = mapped_column(String(30), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_event_provider_ext", "provider", "external_id", unique=True),)


class ApiUsage(Base):
    """Counts calls to rate-limited free APIs, per provider per UTC day."""
    __tablename__ = "api_usage"
    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    day: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ScanResult(Base):
    """Every scan's verdict per pair, kept for audit (candidates are not trades)."""
    __tablename__ = "scan_results"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(20))  # suitable | caution | stand_aside
    alignment: Mapped[str] = mapped_column(String(40))
    candidates: Mapped[list] = mapped_column(JSON, default=list)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class Job(Owned, Base):
    """Background work stored in Postgres (no Redis). Picked up with FOR UPDATE SKIP LOCKED."""
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)  # history_sync | backtest
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued|running|done|failed|cancelled
    progress: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BacktestRun(Owned, Base):
    """One strategy x pair validation result. Always a historical simulation, never a promise."""
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(BigInteger, index=True)
    strategy: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[str] = mapped_column(String(20))
    instrument: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    costs: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict: Mapped[str] = mapped_column(String(30))
    summary: Mapped[dict] = mapped_column(JSON, default=dict)  # metrics for in-sample, out-of-sample, walk-forward
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class RiskSettings(Owned, Base):
    """One row per user. Changed only by that user on Settings; every change is audited. Never loosened automatically."""
    __tablename__ = "risk_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    risk_per_trade_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=0.5)
    max_daily_loss_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=1.0)
    # Signals only: the balance of the user's own trading account, typed in by them, so each signal's size fits it.
    signal_balance: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    max_weekly_loss_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=3.0)
    max_drawdown_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=8.0)
    max_open_positions: Mapped[int] = mapped_column(Integer, default=3)
    max_positions_per_currency: Mapped[int] = mapped_column(Integer, default=2)
    min_reward_risk: Mapped[float] = mapped_column(Numeric(6, 3), default=1.0)
    min_stop_pips: Mapped[float] = mapped_column(Numeric(6, 2), default=5.0)
    max_leverage: Mapped[float] = mapped_column(Numeric(6, 2), default=10.0)
    block_when_calendar_unknown: Mapped[bool] = mapped_column(Boolean, default=True)
    # Instruments this user trades/watches (catalogue names). Default = the 7 majors. Off = no new trades on it.
    enabled_instruments: Mapped[list] = mapped_column(JSON, default=lambda: ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD",
                                                                             "USD_CAD", "USD_CHF", "NZD_USD"],
                                                      server_default='["EUR_USD","GBP_USD","USD_JPY","AUD_USD","USD_CAD","USD_CHF","NZD_USD"]')
    allowed_sessions: Mapped[list] = mapped_column(JSON, default=lambda: ["Sydney", "Tokyo (Asian)", "London", "New York"])
    max_total_risk_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=2.0, server_default="2.0")
    max_correlated_risk_pct: Mapped[float] = mapped_column(Numeric(6, 3), default=1.0, server_default="1.0")
    max_slippage_stop_pct: Mapped[float] = mapped_column(Numeric(6, 2), default=25.0, server_default="25.0")
    min_stop_atr: Mapped[float] = mapped_column(Numeric(6, 2), default=0.5, server_default="0.5")
    disabled_strategies: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # Phase G. Trade management (0 = off): move stop to entry at +X R, trail X ATRs behind the best price,
    # take part of the trade off at +X R.
    be_at_r: Mapped[float] = mapped_column(Numeric(6, 2), default=0, server_default="0")
    trail_atr: Mapped[float] = mapped_column(Numeric(6, 2), default=0, server_default="0")
    partial_at_r: Mapped[float] = mapped_column(Numeric(6, 2), default=0, server_default="0")
    partial_pct: Mapped[float] = mapped_column(Numeric(6, 2), default=50, server_default="50")
    # Pause after a losing streak (whole account, and each strategy on its own). 0 = off.
    max_losing_streak: Mapped[int] = mapped_column(Integer, default=4, server_default="4")
    streak_pause_hours: Mapped[int] = mapped_column(Integer, default=24, server_default="24")
    # Weekend: no new trades in the last X hours before Friday's close; optionally close everything before it.
    weekend_cutoff_hours: Mapped[float] = mapped_column(Numeric(6, 2), default=4, server_default="4")
    close_before_weekend: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Real money only after this many demo/paper trades of the same strategy on the same pair, with a good result.
    min_demo_trades: Mapped[int] = mapped_column(Integer, default=20, server_default="20")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)

    __table_args__ = (Index("uq_risk_settings_user", "user_id", unique=True),)


class PaperAccount(Owned, Base):
    __tablename__ = "paper_account"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    starting_balance: Mapped[float] = mapped_column(Numeric(14, 2), default=10000)
    balance: Mapped[float] = mapped_column(Numeric(14, 2), default=10000)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_paper_account_user", "user_id", unique=True),)


class StrategyDeployment(Owned, Base):
    """A strategy switched on for one pair. Normally needs a 'promising' Lab verdict; owner_choice = the owner switched
    it on anyway (not proven), which trades on paper/demo/signals only — real money keeps its own locks."""
    __tablename__ = "strategy_deployments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy: Mapped[str] = mapped_column(String(40))
    version: Mapped[str] = mapped_column(String(20))
    instrument: Mapped[str] = mapped_column(String(16))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    backtest_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # None = never tested
    owner_choice: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ai_review: Mapped[str] = mapped_column(String(10), default="advisory", server_default="advisory")  # off | advisory | veto
    last_bar_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_deploy_user_strategy_pair", "user_id", "strategy", "instrument", unique=True),)


class Position(Owned, Base):
    """Paper (simulated) positions. Every row is labelled simulated; Phase 6 adds broker-confirmed live ones."""
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    client_order_id: Mapped[str] = mapped_column(String(120), unique=True)  # blocks duplicate orders
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    broker: Mapped[str] = mapped_column(String(20), default="paper", server_default="paper")  # paper | signals | <kind>_<env>
    # Signals only: what the user did with the signal ("took" | "skipped"); None = not answered yet.
    signal_action: Mapped[str | None] = mapped_column(String(10), nullable=True)
    broker_trade_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    strategy: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[str] = mapped_column(String(20))
    instrument: Mapped[str] = mapped_column(String(16), index=True)
    direction: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[float] = mapped_column(Numeric(18, 8))
    stop: Mapped[float] = mapped_column(Numeric(18, 8))
    target: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    risk_usd: Mapped[float] = mapped_column(Numeric(14, 2))
    max_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_spread: Mapped[float] = mapped_column(Numeric(18, 8))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open | closed
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checked_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pnl_usd: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    r: Mapped[float | None] = mapped_column(Numeric(8, 3), nullable=True)
    mfe_pips: Mapped[float] = mapped_column(Numeric(10, 1), default=0)
    mae_pips: Mapped[float] = mapped_column(Numeric(10, 1), default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    # Phase G trade management. risk_usd and R always refer to the ORIGINAL trade.
    initial_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    initial_stop: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    partial_pnl_usd: Mapped[float] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    partial_taken: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    manage_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Phase D trade memory: market type, session, news, spread and expected vs actual entry, saved at open.
    memory: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class TradeIdea(Owned, Base):
    """"Ask me first": a trade the strategies and risk checks approved, waiting for the user's Approve or Reject.
    Nothing is sent to any broker until the user approves it, and every check runs again at that moment."""
    __tablename__ = "trade_ideas"
    __table_args__ = (Index("ux_trade_ideas_once", "user_id", "deployment_id", "bar_time", unique=True),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    deployment_id: Mapped[int] = mapped_column(Integer)
    strategy: Mapped[str] = mapped_column(String(40))
    version: Mapped[str] = mapped_column(String(20))
    instrument: Mapped[str] = mapped_column(String(16))
    direction: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    entry_ref: Mapped[float] = mapped_column(Numeric(18, 8))
    stop: Mapped[float] = mapped_column(Numeric(18, 8))
    target: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    risk_usd: Mapped[float] = mapped_column(Numeric(14, 2))
    max_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    broker: Mapped[str] = mapped_column(String(20))  # the account chosen when it was found; approval needs the same one
    broker_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proposal: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending | approved | rejected | expired | failed
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Decision(Owned, Base):
    """Journal of every trade decision: approved, or rejected with the rules that blocked it."""
    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    source: Mapped[str] = mapped_column(String(20), default="strategy")  # strategy | ai (Phase 5)
    strategy: Mapped[str] = mapped_column(String(40))
    instrument: Mapped[str] = mapped_column(String(16), index=True)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    direction: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(24), index=True)  # approved | rejected | ai_rejected | ai_wait | broker_rejected | unverified
    reason: Mapped[str] = mapped_column(Text)
    proposal: Mapped[dict] = mapped_column(JSON, default=dict)
    checks: Mapped[list] = mapped_column(JSON, default=list)
    position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ai_decision: Mapped[str | None] = mapped_column(String(10), nullable=True)  # APPROVE | REJECT | WAIT | ERROR
    ai_record: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class EquitySnapshot(Owned, Base):
    __tablename__ = "equity_snapshots"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    balance: Mapped[float] = mapped_column(Numeric(14, 2))
    equity: Mapped[float] = mapped_column(Numeric(14, 2))
    open_positions: Mapped[int] = mapped_column(Integer)
    broker: Mapped[str] = mapped_column(String(20), default="paper", server_default="paper")


class AIUsage(Owned, Base):
    """AI calls per user per UTC day, to stay inside the free tier (platform total and per-user caps)."""
    __tablename__ = "ai_usage"
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), primary_key=True)
    day: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ChatMessage(Owned, Base):
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(String(12))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    tools_used: Mapped[list] = mapped_column(JSON, default=list)
    actions: Mapped[list] = mapped_column(JSON, default=list)  # safe actions actually performed
    source: Mapped[str] = mapped_column(String(12), default="ai")  # ai | command
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class ResearchReport(Owned, Base):
    __tablename__ = "research_reports"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    findings: Mapped[list] = mapped_column(JSON, default=list)  # computed by code, not by AI
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # optional AI wording of the findings
    created_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PushSubscription(Owned, Base):
    """A browser/phone that receives push alerts (Web Push)."""
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    endpoint: Mapped[str] = mapped_column(Text)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    failures: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("uq_push_user_endpoint", "user_id", "endpoint", unique=True),)


class NotificationSettings(Owned, Base):
    __tablename__ = "notification_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_opened: Mapped[bool] = mapped_column(Boolean, default=True)
    trade_closed: Mapped[bool] = mapped_column(Boolean, default=True)
    risk_alerts: Mapped[bool] = mapped_column(Boolean, default=True)  # broker/reconcile problems, stop, loss limit
    ai_vetoes: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (Index("uq_notification_settings_user", "user_id", unique=True),)


class NotificationLog(Owned, Base):
    """One row per alert sent; the unique key stops the same alert going out twice."""
    __tablename__ = "notification_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    key: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    delivered: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (Index("uq_notification_user_key", "user_id", "key", unique=True),)


class CustomStrategy(Owned, Base):
    """A trading method copied from a video, stored as rules (data, never code).

    draft -> the owner reads and edits it; approved -> it can be tested in the Lab, and switched on for
    practice only with a 'promising' result; discarded -> hidden and switched off. Editing an approved
    method raises its version and sends it back to draft, so old Lab results no longer count for it.
    """
    __tablename__ = "custom_strategies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    source_url: Mapped[str] = mapped_column(String(300))
    video_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    rules: Mapped[dict] = mapped_column(JSON, default=dict)  # app.strategies.rules.Recipe
    notes: Mapped[dict] = mapped_column(JSON, default=dict)  # AI notes: can_copy, why_not, unclear, assumptions
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)  # draft | approved | discarded
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(255))
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AuthToken(Base):
    """One-time links sent by email (verify email, reset password). Only a hash of the token is stored."""
    __tablename__ = "auth_tokens"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(20))  # verify | reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PlatformSettings(Base):
    """Single row, changed only by the owner on the Admin page."""
    __tablename__ = "platform_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signups_open: Mapped[bool] = mapped_column(Boolean, default=True)
    ai_user_daily_limit: Mapped[int] = mapped_column(Integer, default=30)  # AI calls per non-owner user per day
    max_users: Mapped[int] = mapped_column(Integer, default=200)
    # Retired single switch (now per user on system_state). auto_run_last_at/_result time the server's shared rounds.
    auto_run_on: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    auto_run_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_run_changed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auto_run_last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_run_last_result: Mapped[str | None] = mapped_column(String(500), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class BrokerAccount(Owned, Base):
    """A broker account a user connected. The API token is stored encrypted and is never sent back."""
    __tablename__ = "broker_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # oanda | ctrader | metaapi (MetaTrader 4/5)
    environment: Mapped[str] = mapped_column(String(10))  # practice (demo) | live (real money)
    label: Mapped[str] = mapped_column(String(80), default="")
    account_id: Mapped[str] = mapped_column(String(60))
    token_encrypted: Mapped[str] = mapped_column(Text)
    token_hint: Mapped[str] = mapped_column(String(12), default="")  # last 4 characters, to recognise it
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Non-secret details per kind: MetaApi {region, login, server, platform, suffix}; cTrader {login, broker}.
    extra: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_broker_user_account", "user_id", "kind", "environment", "account_id", unique=True),)


class Briefing(Owned, Base):
    """The daily market briefing: the facts it was built from (all from platform data) and the words shown.
    One per user per trading day, refreshed on request at most once an hour."""
    __tablename__ = "briefings"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True)  # trading day (starts 17:00 New York), YYYY-MM-DD
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    written_by: Mapped[str] = mapped_column(String(20), default="rules")  # rules | ai


class BrokerInstrument(Base):
    """What a broker actually offers, with its own contract specs. broker_key: 'server:oanda' for the platform's
    data account, 'account:<broker_accounts.id>' for a user's connected account. Refreshed at most daily."""
    __tablename__ = "broker_instruments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker_key: Mapped[str] = mapped_column(String(40))
    instrument: Mapped[str] = mapped_column(String(20))
    broker_symbol: Mapped[str | None] = mapped_column(String(40), nullable=True)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    specs: Mapped[dict] = mapped_column(JSON, default=dict)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("uq_broker_instrument", "broker_key", "instrument", unique=True),)


class StopSuggestion(Owned, Base):
    """Phase D: the AI may SUGGEST moving a stop to less risk. Nothing changes until the user taps Approve, and then the
    plain-code stop rules check it again on a fresh price (stops only ever move to less risk, never across price)."""
    __tablename__ = "stop_suggestions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    position_id: Mapped[int] = mapped_column(BigInteger, index=True)
    old_stop: Mapped[float] = mapped_column(Numeric(18, 8))
    new_stop: Mapped[float] = mapped_column(Numeric(18, 8))
    reason: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(20), default="assistant")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|approved|rejected|failed|expired
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PendingOrder(Owned, Base):
    """A limit order (SLP and other zone strategies): waiting for its trading window, then held at the broker with its
    stop and target attached, until it fills (-> a Position) or a cancel rule ends it."""
    __tablename__ = "pending_orders"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    deployment_id: Mapped[int] = mapped_column(BigInteger, index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    broker: Mapped[str] = mapped_column(String(30))
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    strategy: Mapped[str] = mapped_column(String(40))
    version: Mapped[str] = mapped_column(String(20))
    instrument: Mapped[str] = mapped_column(String(16))
    direction: Mapped[int] = mapped_column(Integer)
    units: Mapped[float] = mapped_column(Numeric(20, 4))
    entry: Mapped[float] = mapped_column(Numeric(18, 8))
    stop: Mapped[float] = mapped_column(Numeric(18, 8))
    target: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    invalid_close: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    risk_usd: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12), default="waiting", index=True)  # waiting|placed|filled|cancelled
    reason: Mapped[str] = mapped_column(Text, default="")
    end_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposal: Mapped[dict] = mapped_column(JSON, default=dict)
    position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    placed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Lease(Base):
    """A short lock that works through Neon's pooled connection (where Postgres session locks can get stuck):
    taken and released in single statements, and it expires by itself if the holder is cut off."""
    __tablename__ = "leases"
    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Opportunity(Owned, Base):
    """The watchlist: where each strategy stands on each watched instrument, refreshed by the scanner. Only an
    explanation; nothing here places a trade. score = share of the strategy's own entry rules met (not a win chance)."""
    __tablename__ = "opportunities"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    strategy: Mapped[str] = mapped_column(String(40))
    instrument: Mapped[str] = mapped_column(String(16))
    timeframe: Mapped[str] = mapped_column(String(4))
    direction: Mapped[str | None] = mapped_column(String(4), nullable=True)  # buy | sell
    ready: Mapped[bool] = mapped_column(Boolean, default=False)
    score: Mapped[int] = mapped_column(Integer, default=0)
    met: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")
    conditions: Mapped[list] = mapped_column(JSON, default=list)
    invalidation: Mapped[str] = mapped_column(Text, default="")
    market: Mapped[dict] = mapped_column(JSON, default=dict)
    check: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # trade check for a ready setup (nothing sent)
    # none | developing | almost | candidate | rejected | invalidated | no_data (see app/trading/watch.py STAGES)
    stage: Mapped[str] = mapped_column(String(12), default="none", server_default="none")
    stage_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    price: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    data_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    data_note: Mapped[str] = mapped_column(Text, default="")
    bar_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("uq_opportunity_user_strategy_pair", "user_id", "strategy", "instrument", unique=True),)
