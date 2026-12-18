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

from app.db.session import Base, get_engine  # noqa: E402
from app.db import models  # noqa: E402,F401
from app.main import app  # noqa: E402
from app.market_data import service  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    engine = get_engine()
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("TRUNCATE users, login_attempts, audit_logs, system_state, candles, data_quality_events, economic_events, api_usage, scan_results, jobs, backtest_runs, risk_settings, paper_account, strategy_deployments, positions, decisions, equity_snapshots, ai_usage, chat_messages, research_reports, push_subscriptions, notification_settings, notification_log, custom_strategies RESTART IDENTITY"))
    service.set_adapter(None)
    service.clear_quote_cache()
    from app.market_data import routes as mroutes
    mroutes._watch_cache.update(at=0.0, data=None)
    yield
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
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
