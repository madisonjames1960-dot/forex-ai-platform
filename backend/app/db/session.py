from collections.abc import Iterator

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        if os.environ.get("VERCEL"):
            # Serverless: no long-lived pool (instances freeze between requests). Use Neon's pooled URL.
            _engine = create_engine(url, poolclass=NullPool, pool_pre_ping=True)
        else:
            # pool_pre_ping: Neon closes idle connections; this reconnects cleanly.
            _engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_db() -> Iterator[Session]:
    get_engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
