"""Deterministic migration runner for Sentinel appliance databases."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.models.auth_session import AuthSession
from sentinel.models.incident import IncidentAlert
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
)

logger = logging.getLogger("sentinel.migrations")


def _migration_timestamp() -> str:
    """Return an explicit SQLite-safe UTC timestamp.

    Textual migration statements do not carry SQLAlchemy column type
    information. Passing a ``datetime`` to them falls back to sqlite3's
    deprecated process-global default adapter on Python 3.12+.
    """
    return datetime.now(timezone.utc).isoformat()


async def _table_names(connection) -> set[str]:
    return set(await connection.run_sync(lambda sync: inspect(sync).get_table_names()))


async def _column_names(connection, table: str) -> set[str]:
    return set(
        await connection.run_sync(
            lambda sync: {
                column["name"] for column in inspect(sync).get_columns(table)
            }
        )
    )


async def run_migrations(engine: AsyncEngine) -> list[str]:
    """Apply outstanding additive migrations and return applied versions."""
    applied_now: list[str] = []
    async with engine.begin() as connection:
        await connection.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(20) PRIMARY KEY,
                applied_at DATETIME NOT NULL
            )
            """
        )
        result = await connection.execute(text("SELECT version FROM schema_migrations"))
        applied = {row[0] for row in result}
        tables = await _table_names(connection)

        # Migration 002 predates the runner. Recognize an already-upgraded
        # installation instead of trying to replay its destructive rebuild.
        if "002" not in applied:
            zones_have_profile = (
                "zones" in tables
                and "profile_id" in await _column_names(connection, "zones")
            )
            if "camera_profiles" not in tables or not zones_have_profile:
                raise RuntimeError(
                    "Legacy schema requires migration 002 before Sentinel 2.0; "
                    "run scripts/migrate_jetson.py and retry"
                )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "002", "applied_at": _migration_timestamp()},
            )
            applied_now.append("002")

        if "003" not in applied:
            if "users" not in tables:
                raise RuntimeError("Cannot migrate a database without the users table")
            user_columns = await _column_names(connection, "users")
            if "is_platform_admin" not in user_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN "
                    "is_platform_admin BOOLEAN NOT NULL DEFAULT 0"
                )
            if "token_version" not in user_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"
                )
            await connection.run_sync(
                lambda sync: AuthSession.__table__.create(sync, checkfirst=True)
            )
            await connection.exec_driver_sql(
                """
                UPDATE users
                SET is_platform_admin = 1
                WHERE role = 'admin'
                  AND tenant_id IN (
                      SELECT id FROM tenants WHERE slug = 'system'
                  )
                """
            )
            await connection.exec_driver_sql(
                """
                UPDATE users
                SET email = 'admin@sentinel.com'
                WHERE email = 'admin@sentinel.local'
                  AND tenant_id IN (
                      SELECT id FROM tenants WHERE slug = 'system'
                  )
                """
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "003", "applied_at": _migration_timestamp()},
            )
            applied_now.append("003")

        if "004" not in applied:
            alert_columns = await _column_names(connection, "alerts")
            if "source_event_id" not in alert_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alerts ADD COLUMN source_event_id VARCHAR(64)"
                )
            notification_columns = await _column_names(
                connection, "alert_notifications"
            )
            if "next_attempt_at" not in notification_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alert_notifications "
                    "ADD COLUMN next_attempt_at DATETIME"
                )
            await connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_alerts_source_event_id "
                "ON alerts(source_event_id)"
            )
            await connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_alert_notification_recipient_channel "
                "ON alert_notifications(alert_id, user_id, channel)"
            )
            await connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_alert_notifications_due "
                "ON alert_notifications(delivery_status, next_attempt_at)"
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "004", "applied_at": _migration_timestamp()},
            )
            applied_now.append("004")

        if "005" not in applied:
            tenant_columns = await _column_names(connection, "tenants")
            if "timezone" not in tenant_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE tenants ADD COLUMN "
                    "timezone VARCHAR(64) NOT NULL DEFAULT 'UTC'"
                )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "005", "applied_at": _migration_timestamp()},
            )
            applied_now.append("005")

        if "006" not in applied:
            await connection.run_sync(
                lambda sync: IncidentAlert.__table__.create(sync, checkfirst=True)
            )
            try:
                await connection.exec_driver_sql(
                    """
                    INSERT OR IGNORE INTO incident_alerts (incident_id, alert_id)
                    SELECT incidents.id, CAST(json_each.value AS INTEGER)
                    FROM incidents,
                         json_each(
                           CASE
                             WHEN json_valid(incidents.alert_ids)
                             THEN incidents.alert_ids
                             ELSE '[]'
                           END
                         )
                    JOIN alerts
                      ON alerts.id = CAST(json_each.value AS INTEGER)
                     AND alerts.tenant_id = incidents.tenant_id
                    """
                )
            except Exception:
                logger.warning(
                    "Could not backfill legacy incident memberships",
                    exc_info=True,
                )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "006", "applied_at": _migration_timestamp()},
            )
            applied_now.append("006")

        if "007" not in applied:
            camera_columns = await _column_names(connection, "cameras")
            if "source_fingerprint" not in camera_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE cameras ADD COLUMN source_fingerprint VARCHAR(64)"
                )
            camera_rows = await connection.execute(
                text("SELECT id, source_type, source_uri FROM cameras")
            )
            for camera_id, source_type, stored_uri in camera_rows:
                try:
                    plain_uri = reveal_camera_uri(stored_uri)
                    protected_uri = protect_camera_uri(plain_uri, source_type)
                    fingerprint = camera_source_fingerprint(
                        plain_uri, source_type
                    )
                except Exception:
                    logger.error(
                        "Camera %s credentials could not be migrated",
                        camera_id,
                    )
                    continue
                await connection.execute(
                    text(
                        "UPDATE cameras SET source_uri = :source_uri, "
                        "source_fingerprint = :fingerprint WHERE id = :camera_id"
                    ),
                    {
                        "source_uri": protected_uri,
                        "fingerprint": fingerprint,
                        "camera_id": camera_id,
                    },
                )
            await connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_cameras_source_fingerprint "
                "ON cameras(source_fingerprint)"
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "007", "applied_at": _migration_timestamp()},
            )
            applied_now.append("007")

        if "008" not in applied:
            clip_columns = await _column_names(connection, "alert_clips")
            if "recording_status" not in clip_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alert_clips ADD COLUMN "
                    "recording_status VARCHAR(20) NOT NULL DEFAULT 'ready'"
                )
            if "failure_reason" not in clip_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alert_clips ADD COLUMN failure_reason VARCHAR(200)"
                )
            if "finalized_at" not in clip_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alert_clips ADD COLUMN finalized_at DATETIME"
                )
            await connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_alert_clips_recording_status "
                "ON alert_clips(recording_status, created_at)"
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "008", "applied_at": _migration_timestamp()},
            )
            applied_now.append("008")

        if "009" not in applied:
            await connection.run_sync(
                lambda sync: WebhookDelivery.__table__.create(
                    sync, checkfirst=True
                )
            )
            clip_columns = await _column_names(connection, "alert_clips")
            if "sha256" not in clip_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE alert_clips ADD COLUMN sha256 VARCHAR(64)"
                )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "009", "applied_at": _migration_timestamp()},
            )
            applied_now.append("009")

        if "010" not in applied:
            user_columns = await _column_names(connection, "users")
            if "password_change_required" not in user_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN "
                    "password_change_required BOOLEAN NOT NULL DEFAULT 0"
                )
            # Existing system administrators predate temporary-password
            # tracking. Require one deliberate rotation after this upgrade so
            # a legacy appliance password cannot silently remain in service.
            await connection.exec_driver_sql(
                """
                UPDATE users
                SET password_change_required = 1
                WHERE is_platform_admin = 1
                  AND tenant_id IN (
                      SELECT id FROM tenants WHERE slug = 'system'
                  )
                """
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "010", "applied_at": _migration_timestamp()},
            )
            applied_now.append("010")

    if applied_now:
        logger.info("Applied database migrations: %s", ", ".join(applied_now))
    return applied_now
