from collections.abc import Iterator

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        # prepare_threshold=None: no server-side prepared statements, so Neon's pooled address is safe.
        args = {"connect_timeout": 15, "prepare_threshold": None}
        if os.environ.get("VERCEL"):
            # Serverless: a warm instance serves many requests, so keep a few connections open between them
            # instead of opening a new encrypted link to the database every time (that was slow).
            # pre_ping checks a kept connection before use; recycle drops it before the database would.
            _engine = create_engine(url, pool_size=3, max_overflow=5, pool_timeout=20, pool_recycle=240,
                                    pool_pre_ping=True, connect_args=args)
        else:
            # pool_pre_ping: Neon closes idle connections; this reconnects cleanly.
            _engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, connect_args=args)
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_db() -> Iterator[Session]:
    get_engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
