"""Database engine, session factory, declarative base and the FastAPI session dependency."""

from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings


def normalize_url(url: str) -> str:
    """Accept plain postgres:// and postgresql:// URLs and route them to the psycopg 3 driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def make_engine(url: str) -> Engine:
    url = normalize_url(url)
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        # SQLite connections are used from FastAPI's threadpool, not just the creating thread.
        kwargs["connect_args"] = {"check_same_thread": False}
        if url in ("sqlite://", "sqlite:///:memory:"):
            # An in-memory database lives inside one connection: share that single connection.
            kwargs["poolclass"] = StaticPool
    return create_engine(url, **kwargs)


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


# Arbitrary key for the Postgres advisory lock that serialises schema creation.
_SCHEMA_LOCK_KEY = 74_250_001
_schema_ready = False


def init_schema() -> None:
    """Create missing tables. Safe when several replicas start at once; a no-op once it succeeded.

    Raises SQLAlchemyError if the database is unreachable, so callers can retry later.
    """
    global _schema_ready
    if _schema_ready:
        return
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # Concurrent CREATE TABLE IF NOT EXISTS can still collide in Postgres; take turns.
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SCHEMA_LOCK_KEY})
        Base.metadata.create_all(conn)
    _schema_ready = True


def get_db() -> Iterator[Session]:
    """Yield one session per request; closing it rolls back anything left uncommitted."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
