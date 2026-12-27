"""Tests run against a real PostgreSQL database named in TEST_DATABASE_URL (never your real one)."""
import os

import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@/forex_test?host=/tmp&port=5433")
os.environ.update({
    "DATABASE_URL": TEST_DB,
    "JWT_SECRET": "test-secret-test-secret-test-secret-123456",
    "OWNER_SETUP_KEY": "test-setup-key",
    "ENVIRONMENT": "development",
    "OANDA_API_TOKEN": "",
    "OANDA_ACCOUNT_ID": "",
    "FRONTEND_ORIGINS": "http://localhost:3000",
    "RUN_WORKER": "false",
    "GEMINI_API_KEY": "",
    "CALENDAR_PROVIDER": "none",  # tests never call the real calendar; calendar tests inject a fake client
    "AUTO_MIGRATE": "false",
    "CRON_SECRET": "",
    "VAPID_PUBLIC_KEY": "",
    "VAPID_PRIVATE_KEY": "",
})

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session import Base, get_db, get_engine  # noqa: E402
from app.db import models  # noqa: E402,F401
from app.main import app  # noqa: E402
from app.market_data import service  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

# Most tests are about one person. Their database sessions act as that person (TEST_USER) unless the code
# under test chose a user itself. Tests about several users set TEST_USER["id"] = None and bind on purpose.
TEST_USER = {"id": None}


def _default_user(session):
    if session.info.get("user_id") is None and TEST_USER["id"] is not None:
        session.info["user_id"] = TEST_USER["id"]


event.listen(Session, "do_orm_execute", lambda state: _default_user(state.session), insert=True)
event.listen(Session, "before_flush", lambda s, ctx, inst: _default_user(s), insert=True)


def make_user(email="owner@example.com", role="owner", name="Owner", password="a-strong-pass-123", verified=True):
    from datetime import datetime, timezone
    from app.core.security import hash_password
    from app.db.models import User
    gen = get_db()
    s = next(gen)
    u = User(email=email, name=name, role=role, password_hash=hash_password(password), is_active=True,
             session_version=0, email_verified_at=datetime.now(timezone.utc) if verified else None)
    s.add(u)
    s.commit()
    uid = u.id
    s.close()
    return uid


@pytest.fixture(autouse=True)
def clean_db(request):
    engine = get_engine()
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("TRUNCATE users, login_attempts, audit_logs, system_state, candles, data_quality_events, economic_events, api_usage, scan_results, jobs, backtest_runs, risk_settings, paper_account, strategy_deployments, positions, decisions, equity_snapshots, ai_usage, chat_messages, research_reports, push_subscriptions, notification_settings, notification_log, custom_strategies, auth_tokens, platform_settings, broker_accounts, briefings, broker_instruments, leases, opportunities RESTART IDENTITY CASCADE"))
    service.set_adapter(None)
    service.clear_quote_cache()
    from app.market_data import routes as mroutes
    mroutes._watch_cache.clear()
    from app.analysis import routes as aroutes
    aroutes._scan_cache.clear()
    from app.lab import history as lab_history
    lab_history.forget()
    TEST_USER["id"] = None
    if "db" in request.fixturenames and "auth" not in request.fixturenames:
        TEST_USER["id"] = make_user()
    yield
    from app.core.config import get_settings
    get_settings().auto_trading_allowed = False
    TEST_USER["id"] = None
    service.set_adapter(None)
    service.clear_quote_cache()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth(client):
    r = client.post("/api/auth/setup", json={"setup_key": "test-setup-key", "name": "Owner",
                                             "email": "owner@example.com", "password": "a-strong-pass-123"})
    assert r.status_code == 201
    TEST_USER["id"] = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()["id"]
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(autouse=True)
def _fresh_exness_memory():
    """What the app remembers about Exness accounts lives for the server process; each test starts clean."""
    from app.execution import exness_broker
    exness_broker._SHARED.clear()
    yield
    exness_broker._SHARED.clear()


@pytest.fixture(autouse=True)
def _no_auto_watchlist(monkeypatch, request):
    """The 15-minute watchlist scan is tested in test_watchlist.py; elsewhere it would only slow every cycle."""
    from app.trading import watch
    monkeypatch.setattr(watch, "AUTO", request.module.__name__.endswith("test_watchlist"))


def automatic(client, headers):
    """The owner switches automatic trading on (default off: every trade waits for Approve). For tests of placing,
    filling and managing trades; the approval rule itself is tested in test_approval.py."""
    from app.core.config import get_settings
    get_settings().auto_trading_allowed = True  # the owner's approval of automatic trading (reset after each test)
    r = client.post("/api/trading/automatic", headers=headers, json={"on": True, "confirm": "I want automatic trades"})
    assert r.status_code == 200, r.text
