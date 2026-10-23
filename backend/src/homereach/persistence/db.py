"""Engine/session factory. PostgreSQL is the target; SQLite is used for fast local tests of portable logic."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base

DEFAULT_URL = "sqlite+pysqlite:///./homereach-dev.sqlite"


def make_engine(url: str | None = None, *, pool_size: int = 5, max_overflow: int = 10, pool_timeout: float = 30.0) -> Engine:
    """The pool arguments apply to server databases only (SQLite has its own arrangement). The API passes its settings; the defaults
    are SQLAlchemy's, so command-line tools and tests that do not care keep the behaviour they had."""
    url = url or os.environ.get("HOMEREACH_DATABASE_URL", DEFAULT_URL)
    if url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False, "timeout": 15}}
        if ":memory:" in url or url.endswith("://"):
            kwargs["poolclass"] = StaticPool
        file_db = ":memory:" not in url and not url.endswith("://")
        if file_db:
            kwargs["connect_args"]["isolation_level"] = None  # we emit BEGIN ourselves (see below)
        engine = create_engine(url, **kwargs)

        if file_db:
            @event.listens_for(engine, "begin")
            def _begin_immediate(conn):  # writers serialize; losers wait on busy_timeout then see committed state
                conn.exec_driver_sql("BEGIN IMMEDIATE")

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL" if ":memory:" not in url else "PRAGMA journal_mode=MEMORY")
            cur.close()

        return engine
    return create_engine(url, pool_pre_ping=True, pool_size=pool_size, max_overflow=max_overflow, pool_timeout=pool_timeout)


def create_all(engine: Engine) -> None:
    """Dev/test convenience. Production schema changes go through Alembic (expand/migrate/contract)."""
    Base.metadata.create_all(engine)


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False, future=True)


@contextmanager
def tenant_session(factory: sessionmaker[Session], tenant_id: str) -> Iterator[Session]:
    """Open a transaction scoped to a tenant. On PostgreSQL this sets `app.tenant_id` so row-level security applies;
    application code still filters by tenant (defence in depth)."""
    with factory() as s:
        if s.bind is not None and s.bind.dialect.name == "postgresql":
            s.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
