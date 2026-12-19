"""Deterministic migration runner for Sentinel appliance databases."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.audit_chain import (
    APPEND_ONLY_TRIGGERS,
    APPEND_ONLY_TRIGGERS_PG,
    MerkleAuditBlock,
    MerkleEpochSeal,
)
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.face import (
    FaceComplianceRecord,
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSubjectRequest,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.fleet import DPFederatedRound, E2EEKeyEnvelope, FleetOTABundle
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.outbox import OUTBOX_MODELS
from sentinel.models.pattern import (
    PATTERN_MODELS,
    PatternCalibration,
    PatternEvent,
    PatternFeatureSample,
)
from sentinel.models.sensor import DigitalTwinAsset, RadarSensor, TamperEvent, ThermalConfig
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.provenance.models import PROVENANCE_MODELS, ProvenanceReceipt, RatchetEpochPublicKey
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
)

logger = logging.getLogger("sentinel.migrations")

MIGRATION_VERSIONS: tuple[str, ...] = tuple(f"{v:03d}" for v in range(2, 25))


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


async def _column_length(connection, table: str, column_name: str) -> int | None:
    def _inspect(sync) -> int | None:
        for column in inspect(sync).get_columns(table):
            if column["name"] == column_name:
                return getattr(column["type"], "length", None)
        return None

    return await connection.run_sync(_inspect)


async def run_migrations(engine: AsyncEngine) -> list[str]:
    """Apply outstanding additive migrations and return applied versions."""
    applied_now: list[str] = []
    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        await connection.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(20) PRIMARY KEY,
                applied_at VARCHAR(40) NOT NULL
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

        if "011" not in applied:
            await _migrate_011_footage_integrity(connection, tables)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "011", "applied_at": _migration_timestamp()},
            )
            applied_now.append("011")

        if "012" not in applied:
            await _migrate_012_face_recognition(connection, tables)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "012", "applied_at": _migration_timestamp()},
            )
            applied_now.append("012")

        if "013" not in applied:
            await _migrate_013_early_warning(connection)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "013", "applied_at": _migration_timestamp()},
            )
            applied_now.append("013")

        if "014" not in applied:
            await _migrate_014_risk_eprocess_conformal(connection)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "014", "applied_at": _migration_timestamp()},
            )
            applied_now.append("014")

        if "015" not in applied:
            await _migrate_015_provenance_and_indexes(connection)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "015", "applied_at": _migration_timestamp()},
            )
            applied_now.append("015")

        if "016" not in applied:
            await _migrate_016_integrity_and_schema_sync(connection)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "016", "applied_at": _migration_timestamp()},
            )
            applied_now.append("016")

        for version, fn in (
            ("017", _migrate_017_pq_text_columns_and_pg_triggers),
            ("018", _migrate_018_zero_copy_and_tamper),
            ("019", _migrate_019_clean_models_depth_3d),
            ("020", _migrate_020_multimodal_sensors_and_doa),
            ("021", _migrate_021_c2pa_pq_e2ee_dp_federated),
            ("022", _migrate_022_fleet_redactor_and_sync),
            ("023", _migrate_023_auto_enroll_thresholds),
            ("024", _migrate_024_outbox_and_checkpoints),
        ):
            if version not in applied:
                await fn(connection)
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": version, "applied_at": _migration_timestamp()},
                )
                applied_now.append(version)

    if applied_now:
        logger.info("Applied database migrations: %s", ", ".join(applied_now))
    return applied_now


async def _merkle_has_global_sequence_unique(connection) -> bool:
    def check(sync) -> bool:
        inspector = inspect(sync)
        for index in inspector.get_indexes("merkle_audit_blocks"):
            if index.get("unique") and index.get("column_names") == ["sequence_number"]:
                return True
        for constraint in inspector.get_unique_constraints("merkle_audit_blocks"):
            if constraint.get("column_names") == ["sequence_number"]:
                return True
        return False

    return await connection.run_sync(check)


async def _migrate_011_footage_integrity(connection, tables: set[str]) -> None:
    """Owner dual-control tables and an append-only, per-tenant audit chain.

    The audit chain table is rebuilt only when it still carries the legacy
    global ``UNIQUE(sequence_number)``, which broke every tenant after the
    first. Rows are copied unchanged so existing block hashes stay valid.
    """
    await connection.run_sync(
        lambda sync: FootageChangeRequest.__table__.create(sync, checkfirst=True)
    )
    await connection.run_sync(
        lambda sync: FootageChangeApproval.__table__.create(sync, checkfirst=True)
    )
    if "alerts" in tables:
        alert_columns = await _column_names(connection, "alerts")
        if "evidence_protected_at" not in alert_columns:
            await connection.exec_driver_sql(
                "ALTER TABLE alerts ADD COLUMN evidence_protected_at DATETIME"
            )
        await connection.exec_driver_sql(
            "UPDATE alerts SET evidence_protected_at = :now "
            "WHERE status = 'escalated' AND evidence_protected_at IS NULL",
            {"now": _migration_timestamp()},
        )
    if "merkle_audit_blocks" not in tables:
        await connection.run_sync(
            lambda sync: MerkleAuditBlock.__table__.create(sync, checkfirst=True)
        )
    elif await _merkle_has_global_sequence_unique(connection):
        index_names = await connection.run_sync(
            lambda sync: [
                index["name"]
                for index in inspect(sync).get_indexes("merkle_audit_blocks")
                if index.get("name")
            ]
        )
        for name in index_names:
            await connection.exec_driver_sql(f'DROP INDEX IF EXISTS "{name}"')
        await connection.exec_driver_sql(
            "ALTER TABLE merkle_audit_blocks RENAME TO merkle_audit_blocks_legacy_011"
        )
        await connection.run_sync(lambda sync: MerkleAuditBlock.__table__.create(sync))
        columns = (
            "id, tenant_id, sequence_number, prev_hash, block_hash, actor_id, "
            "action, payload_json, timestamp_iso, created_at"
        )
        await connection.exec_driver_sql(
            f"INSERT INTO merkle_audit_blocks ({columns}) "
            f"SELECT {columns} FROM merkle_audit_blocks_legacy_011"
        )
        await connection.exec_driver_sql("DROP TABLE merkle_audit_blocks_legacy_011")
    triggers = (
        APPEND_ONLY_TRIGGERS_PG
        if connection.dialect.name == "postgresql"
        else APPEND_ONLY_TRIGGERS
    )
    for trigger_sql in triggers:
        await connection.exec_driver_sql(trigger_sql)


def _sql_default(column, dialect_name: str = "sqlite") -> str | None:
    """Dialect-safe literal for a column's scalar Python default (ADD COLUMN)."""
    default = column.default
    if default is None or not getattr(default, "is_scalar", False):
        return None
    value = default.arg
    if isinstance(value, bool):
        if dialect_name == "postgresql":
            return "TRUE" if value else "FALSE"
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


async def _add_missing_columns(connection, model) -> list[str]:
    """ADD COLUMN for every model column missing from the table (additive only)."""
    table = model.__table__
    tables = await _table_names(connection)
    if table.name not in tables:
        return []
    existing = await _column_names(connection, table.name)
    dialect = connection.dialect
    added = []
    for column in table.columns:
        if column.name in existing:
            continue
        ddl = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {column.type.compile(dialect)}"
        literal = _sql_default(column, dialect.name)
        if literal is not None:
            ddl += f" DEFAULT {literal}"
        await connection.exec_driver_sql(ddl)
        added.append(column.name)
    return added


async def _migrate_012_face_recognition(connection, tables: set[str]) -> None:
    """Face recognition 3.0 schema (spec section E: no table rebuild).

    Inside the migration transaction: turn on ``secure_delete``, blank every
    legacy plaintext embedding, add columns, and create the new tables. Legacy
    identities are marked ``legacy_unverified`` and must be re-enrolled with a
    recorded basis; legacy watchlist rows expire in 30 days. ``VACUUM`` cannot run
    inside a transaction, so it is left to a maintenance job.
    """
    if connection.dialect.name == "sqlite":
        await connection.exec_driver_sql("PRAGMA secure_delete=ON")
    await connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS maintenance_flags ("
        "key VARCHAR(64) PRIMARY KEY, created_at VARCHAR(40) NOT NULL)"
    )
    # Schedule VACUUM after 012 only when legacy non-empty known_faces embeddings existed.
    if "known_faces" in tables:
        has_legacy_blobs = (
            await connection.exec_driver_sql(
                "SELECT 1 FROM known_faces WHERE length(embedding) > 0 LIMIT 1"
            )
        ).first() is not None
        if has_legacy_blobs:
            await connection.execute(
                text("INSERT OR IGNORE INTO maintenance_flags(key, created_at) VALUES ('vacuum_after_012', :now)"),
                {"now": _migration_timestamp()},
            )
    for model in (
        Site,
        FaceSettings,
        FaceRelease,
        KnownFaceSample,
        FaceComplianceRecord,
        FaceSubjectRequest,
        FaceSuppressionTemplate,
    ):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
    await _add_missing_columns(connection, FaceSettings)
    if "cameras" in tables:
        await _add_missing_columns(connection, Camera)
    if "face_recognition_log" in tables:
        await _add_missing_columns(connection, FaceRecognitionLog)
    if "known_faces" not in tables:
        await connection.run_sync(lambda sync: KnownFace.__table__.create(sync, checkfirst=True))
        return
    added = await _add_missing_columns(connection, KnownFace)
    await connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_known_faces_enroll_key "
        "ON known_faces(tenant_id, enroll_key)"
    )
    if "legacy_unverified" in added:
        expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        await connection.execute(
            text(
                "UPDATE known_faces SET legacy_unverified = 1, "
                "enrollment_status = 'needs_reenrollment', "
                "expires_at = CASE WHEN alert_on_sight = 1 THEN :expires ELSE expires_at END"
            ),
            {"expires": expires},
        )
    # Legacy 512-d InsightFace embeddings were plaintext biometric data. They are
    # never read again; overwrite them so secure_delete zeroes the old pages.
    await connection.exec_driver_sql(
        "UPDATE known_faces SET embedding = x'' WHERE length(embedding) > 0"
    )


async def _migrate_013_early_warning(connection) -> None:
    """Early Warning tables (plan §6 F9 + F6). Additive: new tables only.

    No existing table is altered; rolling back to 2.x leaves these tables
    unused. Back up before upgrading (documented in the 3.0.0 notes).
    """
    for model in PATTERN_MODELS:
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
    # source_msg_id is UNIQUE in the table definition (the worker's idempotency
    # guard: INSERT ... ON CONFLICT (source_msg_id) DO NOTHING).
    await connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_pattern_events_tenant_camera_created "
        "ON pattern_events(tenant_id, camera_id, created_at)"
    )


async def _migrate_014_risk_eprocess_conformal(connection) -> None:
    """Anytime-valid e-process, conformal uncertainty, and HT propensity columns (E2).

    Idempotently adds ``hessian_diag_json``, ``conformal_q_json``, and
    ``eprocess_cfg_json`` to ``pattern_calibrations``; ``sampling_propensity``
    (``FLOAT DEFAULT 1.0``) to ``pattern_feature_samples``; and ``e_value``,
    ``conformal_p``, and ``epistemic_sd`` to ``pattern_events``.
    """
    for model in PATTERN_MODELS:
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
    await _add_missing_columns(connection, PatternCalibration)
    await _add_missing_columns(connection, PatternFeatureSample)
    await _add_missing_columns(connection, PatternEvent)
    await connection.exec_driver_sql(
        "UPDATE pattern_feature_samples SET sampling_propensity = 1.0 "
        "WHERE sampling_propensity IS NULL"
    )


async def _migrate_015_provenance_and_indexes(connection) -> None:
    """Provenance persistence tables and composite performance indexes."""
    for model in (*PROVENANCE_MODELS, FaceRecognitionLog, PatternEvent):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
    await connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_face_recognition_log_tenant_face_created "
        "ON face_recognition_log(tenant_id, known_face_id, created_at)"
    )
    await connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_face_recognition_log_tenant_camera_created "
        "ON face_recognition_log(tenant_id, camera_id, created_at)"
    )
    await connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_pattern_events_tenant_pattern_capture "
        "ON pattern_events(tenant_id, pattern, capture_ts)"
    )


async def _migrate_016_integrity_and_schema_sync(connection) -> None:
    """Create any missing v3 ORM tables and missing unique constraint on face_recognition_log.source_event_id."""
    from sentinel.models.base import Base  # noqa: PLC0415

    # Ensure every v3 ORM model table is imported and registered on Base.metadata.
    import sentinel.models  # noqa: F401, PLC0415
    import sentinel.provenance.models  # noqa: F401, PLC0415

    await connection.run_sync(lambda sync: Base.metadata.create_all(sync, checkfirst=True))
    await _add_missing_columns(connection, FaceRecognitionLog)
    await connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_face_recognition_log_source_event_id "
        "ON face_recognition_log(source_event_id)"
    )
    await connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_alert_clips_recording_status "
        "ON alert_clips(recording_status, created_at)"
    )


async def _widen_sqlite_column_by_rebuild(
    connection,
    model,
    columns_csv: str,
    *,
    backup_suffix: str = "legacy_017",
    child_models: tuple = (),
) -> None:
    """Rebuild an existing SQLite table cleanly while preserving any FK child tables."""
    table_name = model.__table__.name
    backup_name = f"{table_name}_{backup_suffix}"
    existing_tables = await _table_names(connection)

    saved_children: list[tuple[object, list[str], list[dict]]] = []
    for child_model in child_models:
        child_table = child_model.__table__.name
        if child_table not in existing_tables:
            continue
        existing_child_cols = await _column_names(connection, child_table)
        child_cols = [
            col.name for col in child_model.__table__.columns if col.name in existing_child_cols
        ]
        cols_sql = ", ".join(child_cols)
        rows = (
            await connection.execute(text(f"SELECT {cols_sql} FROM {child_table}"))
        ).mappings().all()
        saved_children.append((child_model, child_cols, [dict(r) for r in rows]))
        await connection.exec_driver_sql(f"DROP TABLE {child_table}")

    indexes = await connection.run_sync(
        lambda sync: [
            idx["name"] for idx in inspect(sync).get_indexes(table_name) if idx.get("name")
        ]
    )
    for idx_name in indexes:
        await connection.exec_driver_sql(f'DROP INDEX IF EXISTS "{idx_name}"')
    await connection.exec_driver_sql(f"ALTER TABLE {table_name} RENAME TO {backup_name}")
    await connection.run_sync(lambda sync: model.__table__.create(sync, checkfirst=True))
    await connection.exec_driver_sql(
        f"INSERT INTO {table_name} ({columns_csv}) SELECT {columns_csv} FROM {backup_name}"
    )
    await connection.exec_driver_sql(f"DROP TABLE {backup_name}")

    for child_model, child_cols, child_rows in saved_children:
        await connection.run_sync(
            lambda sync, m=child_model: m.__table__.create(sync, checkfirst=True)
        )
        if child_rows:
            child_table = child_model.__table__.name
            cols_sql = ", ".join(child_cols)
            params_sql = ", ".join(f":{col}" for col in child_cols)
            await connection.execute(
                text(f"INSERT INTO {child_table} ({cols_sql}) VALUES ({params_sql})"),
                child_rows,
            )


async def _migrate_017_pq_text_columns_and_pg_triggers(connection) -> None:
    """Widen PQ key/seal columns to TEXT and install dialect-appropriate Merkle triggers."""
    tables = await _table_names(connection)
    if connection.dialect.name == "postgresql":
        if "ratchet_epoch_pubkeys" in tables:
            await connection.exec_driver_sql(
                "ALTER TABLE ratchet_epoch_pubkeys ALTER COLUMN public_key_b64 TYPE TEXT"
            )
        if "merkle_epoch_seals" in tables:
            await connection.exec_driver_sql(
                "ALTER TABLE merkle_epoch_seals ALTER COLUMN signature_base64 TYPE TEXT"
            )
        if "merkle_audit_blocks" in tables:
            for trigger_sql in APPEND_ONLY_TRIGGERS_PG:
                await connection.exec_driver_sql(trigger_sql)
    else:
        if "ratchet_epoch_pubkeys" in tables:
            await _widen_sqlite_column_by_rebuild(
                connection,
                RatchetEpochPublicKey,
                "id, vault_id, epoch_id, backend_type, public_key_b64, public_key_pem, "
                "public_key_fingerprint, prev_epoch_fingerprint, sealed_at",
            )
        if "merkle_epoch_seals" in tables:
            await _widen_sqlite_column_by_rebuild(
                connection,
                MerkleEpochSeal,
                "id, tenant_id, epoch_index, start_sequence, end_sequence, merkle_root, "
                "signature_base64, public_key_fingerprint, sealed_at",
            )
        if "merkle_audit_blocks" in tables:
            for trigger_sql in APPEND_ONLY_TRIGGERS:
                await connection.exec_driver_sql(trigger_sql)

    for model in (RatchetEpochPublicKey, MerkleEpochSeal):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))


async def _migrate_018_zero_copy_and_tamper(connection) -> None:
    """Sentinel 4.0 decode backend metadata and GPU tamper_events table."""
    await _add_missing_columns(connection, Camera)
    await connection.run_sync(lambda sync: TamperEvent.__table__.create(sync, checkfirst=True))


async def _migrate_019_clean_models_depth_3d(connection) -> None:
    """Clean-room biometric model lineage, metric 3D calibration, 3D zones, and VLM triage JSON."""
    for model in (KnownFace, CameraCalibration, Zone, Incident):
        await _add_missing_columns(connection, model)


async def _migrate_020_multimodal_sensors_and_doa(connection) -> None:
    """Multi-modal mmWave radar, LWIR thermal, Digital Twin assets, and acoustic DOA columns."""
    for model in (RadarSensor, ThermalConfig, DigitalTwinAsset):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
    for model in (FloorPlan, AcousticConfig, AcousticEventLog):
        await _add_missing_columns(connection, model)


async def _migrate_021_c2pa_pq_e2ee_dp_federated(connection) -> None:
    """C2PA/TSA/PQ provenance fields, E2EE Shamir key envelopes, and DP-FedAvg rounds."""
    await _add_missing_columns(connection, ProvenanceReceipt)
    for model in (E2EEKeyEnvelope, DPFederatedRound):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))


async def _migrate_022_fleet_redactor_and_sync(connection) -> None:
    """Fleet OTA bundles, FOIA/GDPR disclosure escrow packs, and full v4 ORM metadata sync."""
    from sentinel.models.base import Base  # noqa: PLC0415
    import sentinel.models  # noqa: F401, PLC0415
    import sentinel.provenance.models  # noqa: F401, PLC0415

    await connection.run_sync(lambda sync: Base.metadata.create_all(sync, checkfirst=True))
    for model in (FleetOTABundle, DisclosurePack):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))


async def _migrate_023_auto_enroll_thresholds(connection) -> None:
    """Add nullable FaceSettings auto-enrollment quality threshold override columns."""
    await _add_missing_columns(connection, FaceSettings)


async def _migrate_024_outbox_and_checkpoints(connection) -> None:
    """Create durable job/outbox/checkpoint tables and widen footage_change_requests.status."""
    for model in OUTBOX_MODELS:
        await connection.run_sync(
            lambda sync, m=model: m.__table__.create(sync, checkfirst=True)
        )

    tables = await _table_names(connection)
    if "footage_change_requests" not in tables:
        return

    status_len = await _column_length(connection, "footage_change_requests", "status")
    if status_len is None or status_len >= 40:
        return

    if connection.dialect.name == "postgresql":
        await connection.exec_driver_sql(
            "ALTER TABLE footage_change_requests ALTER COLUMN status TYPE VARCHAR(40)"
        )
    else:
        existing_cols = await _column_names(connection, "footage_change_requests")
        cols_csv = ", ".join(
            col.name
            for col in FootageChangeRequest.__table__.columns
            if col.name in existing_cols
        )
        await _widen_sqlite_column_by_rebuild(
            connection,
            FootageChangeRequest,
            cols_csv,
            backup_suffix="legacy_024",
            child_models=(FootageChangeApproval, FleetOTABundle),
        )
