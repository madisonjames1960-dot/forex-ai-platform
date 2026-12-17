"""Apply Alembic migrations at startup. A Postgres advisory lock makes sure that when several serverless
instances start at once, only one migrates and the others wait."""
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.db.session import get_engine

log = logging.getLogger("migrate")
LOCK_ID = 727_001  # any constant number, shared by all instances
BACKEND_DIR = Path(__file__).resolve().parents[2]


def upgrade_head() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:id)"), {"id": LOCK_ID})
        try:
            command.upgrade(cfg, "head")
            log.info("database is at the latest migration")
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
            conn.commit()
