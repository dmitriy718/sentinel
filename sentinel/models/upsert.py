"""Dialect-safe insert-or-ignore helpers for SQLite and PostgreSQL."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


def dialect_insert(session: AsyncSession):
    """Return the dialect-specific SQLAlchemy ``insert`` callable."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert  # noqa: PLC0415

        return insert
    from sqlalchemy.dialects.sqlite import insert  # noqa: PLC0415

    return insert


def insert_do_nothing_sql(dialect_name: str, table_name: str, conflict_col: str) -> str:
    """Return parameterized-safe idempotent INSERT prefix for migrations/cutover."""
    if dialect_name == "postgresql":
        return (
            f"INSERT INTO {table_name} /* ... */ ON CONFLICT ({conflict_col}) DO NOTHING"
        )
    return f"INSERT OR IGNORE INTO {table_name} /* {conflict_col} */"
