"""Regression coverage for additive appliance schema migrations."""

from __future__ import annotations

from sqlalchemy import text

from sentinel.migrations.runner import run_migrations
from sentinel.models.base import get_engine


async def test_migration_010_requires_legacy_system_admin_rotation(tmp_path):
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'legacy.db').as_posix()}"
    engine = get_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                """
                CREATE TABLE schema_migrations (
                    version VARCHAR(20) PRIMARY KEY,
                    applied_at DATETIME NOT NULL
                )
                """
            )
            await connection.exec_driver_sql(
                """
                CREATE TABLE tenants (
                    id INTEGER PRIMARY KEY,
                    slug VARCHAR(63) NOT NULL
                )
                """
            )
            await connection.exec_driver_sql(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    is_platform_admin BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, '2026-01-01T00:00:00+00:00')"
                ),
                [{"version": f"{version:03d}"} for version in range(2, 10)],
            )
            await connection.exec_driver_sql(
                "INSERT INTO tenants(id, slug) VALUES (1, 'system'), (2, 'store')"
            )
            await connection.exec_driver_sql(
                """
                INSERT INTO users(id, tenant_id, email, is_platform_admin)
                VALUES
                    (1, 1, 'admin@sentinel.com', 1),
                    (2, 2, 'owner@example.com', 0)
                """
            )

        assert await run_migrations(engine) == [
            "010", "011", "012", "013", "014", "015", "016",
            "017", "018", "019", "020", "021", "022", "023",
        ]

        async with engine.connect() as connection:
            columns = await connection.exec_driver_sql("PRAGMA table_info(users)")
            assert "password_change_required" in {
                row[1] for row in columns.fetchall()
            }
            rows = await connection.exec_driver_sql(
                "SELECT id, password_change_required FROM users ORDER BY id"
            )
            assert rows.fetchall() == [(1, 1), (2, 0)]

        assert await run_migrations(engine) == []
    finally:
        await engine.dispose()
