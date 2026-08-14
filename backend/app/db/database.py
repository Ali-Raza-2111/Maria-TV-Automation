"""SQLAlchemy engine and session wiring.

The engine is built on first use rather than at import. Creating it eagerly
makes ``import app.db.database`` load the DBAPI driver, which in turn means the
whole app — and every unit test — can't be imported without a configured
database. Deferring it keeps the nodes and graph importable in isolation, which
is the point of the layout in CLAUDE.md.
"""

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        settings.sqlalchemy_url,
        pool_pre_ping=True,  # Render's Postgres drops idle connections
        pool_size=5,
        max_overflow=5,
    )


@lru_cache
def _get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(
        bind=get_engine(), autoflush=False, expire_on_commit=False
    )


def SessionLocal() -> Session:  # noqa: N802 - keeps the SQLAlchemy idiom
    """Open a new session, building the engine on first call."""
    return _get_sessionmaker()()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create tables if they don't exist.

    Fine for this project's scale. If the schema starts changing after launch,
    replace this with Alembic rather than adding columns by hand.
    """
    from app.db import models  # noqa: F401  (registers models on Base)

    Base.metadata.create_all(bind=get_engine())
