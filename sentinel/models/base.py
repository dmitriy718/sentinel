"""SQLAlchemy async engine, session factory, and declarative base."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy import MetaData, event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""

    metadata = MetaData(naming_convention=convention)


def get_engine(url: str, echo: bool = False) -> AsyncEngine:
    """Create an async SQLAlchemy engine with safe SQLite/PostgreSQL HA defaults."""
    if url.startswith("sqlite") and ":memory:" not in url and not url.endswith(":///"):
        from pathlib import Path

        db_path = url.split("sqlite+aiosqlite:///")[-1].split("sqlite:///")[-1]
        if db_path and not db_path.startswith(":"):
            try:
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    engine_kwargs: dict = {"echo": echo, "pool_pre_ping": True}
    if url.startswith("postgresql"):
        engine_kwargs.update(
            {
                "pool_size": 12,
                "max_overflow": 24,
                "pool_recycle": 1800,
            }
        )

    engine = create_async_engine(url, **engine_kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine.sync_engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if ":memory:" not in url and not url.endswith(":///"):
                cursor.execute("PRAGMA secure_delete=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()
    return engine


async def get_session(
    engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
