"""Apply Alembic migrations at startup.

Fast path: one small query reads the database's migration number. If it already matches the newest
migration in the code (the usual case), nothing else runs, so a cold start stays quick.
Otherwise a Postgres transaction lock makes sure that when several serverless instances start at once,
only one migrates and the others wait."""
import logging
import re
from pathlib import Path

from sqlalchemy import text

from app.db.session import get_engine

log = logging.getLogger("migrate")
LOCK_ID = 727_001  # any constant number, shared by all instances
BACKEND_DIR = Path(__file__).resolve().parents[2]


def _config(connection=None):
    from alembic.config import Config  # imported only when a migration really runs (it is slow to load)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["configure_logger"] = False  # keep the app's own log settings
    if connection is not None:
        cfg.attributes["connection"] = connection  # reuse this connection instead of opening another
    return cfg


_REV = re.compile(r"^revision(?:\s*:[^=]*)?=\s*['\"]([0-9a-zA-Z_]+)['\"]", re.M)
_DOWN = re.compile(r"^down_revision(?:\s*:[^=]*)?=\s*(.+)$", re.M)


def code_heads() -> set[str]:
    """The newest migration number(s) in the code, read straight from the files (no Alembic import)."""
    revs, downs = set(), set()
    for f in (BACKEND_DIR / "alembic" / "versions").glob("*.py"):
        src = f.read_text(encoding="utf-8")
        rev = _REV.search(src)
        if not rev:
            continue
        revs.add(rev.group(1))
        down = _DOWN.search(src)
        if down:
            downs.update(re.findall(r"['\"]([0-9a-zA-Z_]+)['\"]", down.group(1)))
    return revs - downs


def db_revisions(conn) -> set[str]:
    if conn.execute(text("SELECT to_regclass('alembic_version')")).scalar() is None:
        return set()  # a brand-new database
    return {r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))}


def upgrade_head() -> None:
    heads = code_heads()
    engine = get_engine()
    with engine.connect() as conn:
        if db_revisions(conn) == heads:
            conn.rollback()
            return  # already up to date
        conn.rollback()
        # One transaction holds the lock and the migration, so it also works through Neon's pooler.
        conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": LOCK_ID})
        if db_revisions(conn) == heads:  # another instance finished it while we waited
            conn.rollback()
            return
        from alembic import command
        command.upgrade(_config(conn), "head")
        conn.commit()  # also releases the lock
        log.info("database is at the latest migration")
