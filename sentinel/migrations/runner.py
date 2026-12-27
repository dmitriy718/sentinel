"""Deterministic migration runner for Sentinel appliance databases."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import bindparam, inspect, text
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
from sentinel.models.fleet import (
    DPFederatedRound,
    DPFederatedRoundParticipant,
    DPPrivacyAccountant,
    E2EEKeyEnvelope,
    FederatedSiteKey,
    FleetOTABundle,
    OTAAntiRollbackState,
)
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.outbox import OUTBOX_MODELS, MigrationCheckpoint
from sentinel.models.pattern import (
    PATTERN_MODELS,
    PatternCalibration,
    PatternEvent,
    PatternFeatureSample,
)
from sentinel.models.plate_read import VehicleOfInterest
from sentinel.models.plugin import InstalledPlugin
from sentinel.models.reid import CameraTopologyEdge
from sentinel.models.s3_archive import S3ArchiveConfig
from sentinel.models.sensor import DigitalTwinAsset, RadarSensor, TamperEvent, ThermalConfig
from sentinel.models.sso import SSOIdentityLink
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.provenance.models import PROVENANCE_MODELS, ProvenanceReceipt, RatchetEpochPublicKey
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    is_camera_uri_protected,
    protect_camera_uri,
    redact_credentials_in_text,
    reveal_camera_uri,
    scan_unprotected_camera_uris_sync,
)

logger = logging.getLogger("sentinel.migrations")

MIGRATION_VERSIONS: tuple[str, ...] = tuple(f"{v:03d}" for v in range(2, 32))
MIGRATION_006_TASK_NAME = "incident_alerts_backfill"
MIGRATION_006_BATCH_SIZE = 200
MIGRATION_006_MAX_TRACKED_MALFORMED = 500
MIGRATION_006_MAX_TRACKED_ERRORS = 100
MIGRATION_007_TASK_NAME = "camera_credentials_encrypt"
MIGRATION_027_TASK_NAME = "camera_credentials_audit"


def _migration_timestamp() -> str:
    """Return an explicit SQLite-safe UTC timestamp.

    Textual migration statements do not carry SQLAlchemy column type
    information. Passing a ``datetime`` to them falls back to sqlite3's
    deprecated process-global default adapter on Python 3.12+.
    """
    return datetime.now(timezone.utc).isoformat()


def _checkpoint_timestamp(dialect_name: str) -> datetime | str:
    """Return a dialect-safe UTC timestamp for ``migration_checkpoints.updated_at``."""
    if dialect_name == "postgresql":
        return datetime.now(timezone.utc)
    return _migration_timestamp()


def parse_incident_alert_ids(raw_value: Any) -> tuple[list[int] | None, str | None]:
    """Parse ``incidents.alert_ids`` into a deduplicated list of integer alert IDs.

    Returns ``(alert_ids, None)`` when valid or ``(None, reason)`` when malformed.
    """
    if raw_value is None:
        return [], None

    parsed: Any
    if isinstance(raw_value, (bytes, bytearray)):
        try:
            raw_value = raw_value.decode("utf-8")
        except UnicodeDecodeError as exc:
            return None, f"invalid_utf8: {exc.reason}"

    if isinstance(raw_value, str):
        try:
            parsed = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            return None, f"invalid_json: {exc.msg}"
    else:
        parsed = raw_value

    if not isinstance(parsed, list):
        return None, f"expected_json_list_got_{type(parsed).__name__}"

    deduped: list[int] = []
    seen: set[int] = set()
    for item in parsed:
        if isinstance(item, bool) or not isinstance(item, int):
            return None, f"non_integer_alert_id_{type(item).__name__}"
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped, None


async def _insert_incident_alert_idempotent(
    connection,
    incident_id: int,
    alert_id: int,
) -> bool:
    """Insert ``(incident_id, alert_id)`` idempotently across SQLite and PostgreSQL."""
    if connection.dialect.name == "postgresql":
        sql = (
            "INSERT INTO incident_alerts (incident_id, alert_id) "
            "VALUES (:incident_id, :alert_id) "
            "ON CONFLICT (incident_id, alert_id) DO NOTHING"
        )
    else:
        sql = (
            "INSERT OR IGNORE INTO incident_alerts (incident_id, alert_id) "
            "VALUES (:incident_id, :alert_id)"
        )
    result = await connection.execute(
        text(sql),
        {"incident_id": incident_id, "alert_id": alert_id},
    )
    return bool(result.rowcount and result.rowcount > 0)


async def _backfill_incident_alerts_batch(
    connection,
    *,
    cursor_id: int,
    batch_size: int,
    has_alerts_table: bool,
) -> dict[str, Any]:
    """Process one ordered batch of ``incidents`` for Migration 006."""
    rows = (
        await connection.execute(
            text(
                "SELECT id, tenant_id, alert_ids FROM incidents "
                "WHERE id > :cursor ORDER BY id LIMIT :limit"
            ),
            {"cursor": cursor_id, "limit": batch_size},
        )
    ).fetchall()

    if not rows:
        return {
            "row_count": 0,
            "last_id": cursor_id,
            "failed_rows": 0,
            "malformed_entries": [],
            "inserted_links": 0,
            "cross_tenant_skipped": 0,
            "missing_alert_skipped": 0,
        }

    last_id = cursor_id
    failed_rows = 0
    malformed_entries: list[tuple[int, str]] = []
    inserted_links = 0
    cross_tenant_skipped = 0
    missing_alert_skipped = 0

    alert_lookup_stmt = text(
        "SELECT id, tenant_id FROM alerts WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))

    for row in rows:
        incident_id = int(row[0])
        incident_tenant_id = row[1]
        raw_alert_ids = row[2]
        last_id = incident_id

        alert_ids, parse_error = parse_incident_alert_ids(raw_alert_ids)
        if parse_error is not None:
            failed_rows += 1
            malformed_entries.append((incident_id, parse_error))
            continue

        if not alert_ids:
            continue

        if not has_alerts_table:
            missing_alert_skipped += len(alert_ids)
            continue

        alert_rows = (
            await connection.execute(alert_lookup_stmt, {"ids": alert_ids})
        ).fetchall()
        alert_tenants = {int(aid): a_tenant for aid, a_tenant in alert_rows}

        for alert_id in alert_ids:
            if alert_id not in alert_tenants:
                missing_alert_skipped += 1
                continue
            if alert_tenants[alert_id] != incident_tenant_id:
                cross_tenant_skipped += 1
                continue
            if await _insert_incident_alert_idempotent(connection, incident_id, alert_id):
                inserted_links += 1

    return {
        "row_count": len(rows),
        "last_id": last_id,
        "failed_rows": failed_rows,
        "malformed_entries": malformed_entries,
        "inserted_links": inserted_links,
        "cross_tenant_skipped": cross_tenant_skipped,
        "missing_alert_skipped": missing_alert_skipped,
    }


def _merge_checkpoint_details(
    existing: dict[str, Any],
    batch: dict[str, Any],
) -> dict[str, Any]:
    malformed_ids: list[int] = [
        int(x) for x in existing.get("malformed_incident_ids", [])
    ]
    malformed_set = set(malformed_ids)
    malformed_truncated = bool(existing.get("malformed_truncated", False))
    malformed_errors: dict[str, str] = dict(existing.get("malformed_errors", {}))

    for incident_id, reason in batch["malformed_entries"]:
        if incident_id not in malformed_set:
            if len(malformed_ids) < MIGRATION_006_MAX_TRACKED_MALFORMED:
                malformed_ids.append(incident_id)
                malformed_set.add(incident_id)
            else:
                malformed_truncated = True
        if len(malformed_errors) < MIGRATION_006_MAX_TRACKED_ERRORS:
            malformed_errors[str(incident_id)] = reason

    return {
        "malformed_incident_ids": malformed_ids,
        "malformed_truncated": malformed_truncated,
        "malformed_errors": malformed_errors,
        "inserted_links": int(existing.get("inserted_links", 0))
        + int(batch["inserted_links"]),
        "cross_tenant_skipped": int(existing.get("cross_tenant_skipped", 0))
        + int(batch["cross_tenant_skipped"]),
        "missing_alert_skipped": int(existing.get("missing_alert_skipped", 0))
        + int(batch["missing_alert_skipped"]),
    }


async def _migrate_006_incident_alerts_resumable(
    engine: AsyncEngine,
    *,
    batch_size: int | None = None,
) -> bool:
    """Dialect-safe, resumable, checkpointed backfill of ``incident_alerts`` (Migration 006).

    Commits progress per batch to ``migration_checkpoints``. On any database or
    operational error, records ``status='failed'`` + ``last_error`` and re-raises
    without recording ``'006'`` in ``schema_migrations``.
    """
    effective_batch_size = batch_size or MIGRATION_006_BATCH_SIZE

    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        already = (
            await conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = '006'")
            )
        ).first()
        if already is not None:
            return False

        await conn.run_sync(
            lambda sync: IncidentAlert.__table__.create(sync, checkfirst=True)
        )
        await conn.run_sync(
            lambda sync: MigrationCheckpoint.__table__.create(sync, checkfirst=True)
        )

        tables = await _table_names(conn)
        has_incidents = "incidents" in tables
        has_alerts = "alerts" in tables
        now_ts = _checkpoint_timestamp(conn.dialect.name)

        if not has_incidents:
            existing_cp = (
                await conn.execute(
                    text(
                        "SELECT id FROM migration_checkpoints "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {"task": MIGRATION_006_TASK_NAME},
                )
            ).first()
            empty_details = json.dumps({"malformed_incident_ids": []})
            if existing_cp is None:
                await conn.execute(
                    text(
                        "INSERT INTO migration_checkpoints "
                        "(migration_version, task_name, status, cursor_id, total_rows, "
                        "processed_rows, failed_rows, details_json, last_error, updated_at) "
                        "VALUES ('006', :task, 'completed', 0, 0, 0, 0, :details, NULL, :updated_at)"
                    ),
                    {
                        "task": MIGRATION_006_TASK_NAME,
                        "details": empty_details,
                        "updated_at": now_ts,
                    },
                )
            else:
                await conn.execute(
                    text(
                        "UPDATE migration_checkpoints SET status = 'completed', "
                        "last_error = NULL, updated_at = :updated_at "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {"task": MIGRATION_006_TASK_NAME, "updated_at": now_ts},
                )
            await conn.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "006", "applied_at": _migration_timestamp()},
            )
            return True

        total_rows = int(
            (await conn.execute(text("SELECT COUNT(*) FROM incidents"))).scalar_one()
            or 0
        )
        checkpoint_row = (
            await conn.execute(
                text(
                    "SELECT cursor_id, processed_rows, failed_rows, details_json "
                    "FROM migration_checkpoints "
                    "WHERE migration_version = '006' AND task_name = :task"
                ),
                {"task": MIGRATION_006_TASK_NAME},
            )
        ).first()

        if checkpoint_row is not None:
            cursor_id = int(checkpoint_row[0] or 0)
            processed_rows = int(checkpoint_row[1] or 0)
            failed_rows = int(checkpoint_row[2] or 0)
            try:
                details = json.loads(checkpoint_row[3] or "{}")
                if not isinstance(details, dict):
                    details = {}
            except (TypeError, ValueError):
                details = {}
            await conn.execute(
                text(
                    "UPDATE migration_checkpoints "
                    "SET status = 'in_progress', total_rows = :total_rows, "
                    "last_error = NULL, updated_at = :updated_at "
                    "WHERE migration_version = '006' AND task_name = :task"
                ),
                {
                    "total_rows": total_rows,
                    "updated_at": now_ts,
                    "task": MIGRATION_006_TASK_NAME,
                },
            )
        else:
            cursor_id = 0
            processed_rows = 0
            failed_rows = 0
            details = {
                "malformed_incident_ids": [],
                "malformed_truncated": False,
                "malformed_errors": {},
                "inserted_links": 0,
                "cross_tenant_skipped": 0,
                "missing_alert_skipped": 0,
            }
            await conn.execute(
                text(
                    "INSERT INTO migration_checkpoints "
                    "(migration_version, task_name, status, cursor_id, total_rows, "
                    "processed_rows, failed_rows, details_json, last_error, updated_at) "
                    "VALUES ('006', :task, 'in_progress', 0, :total_rows, 0, 0, "
                    ":details, NULL, :updated_at)"
                ),
                {
                    "task": MIGRATION_006_TASK_NAME,
                    "total_rows": total_rows,
                    "details": json.dumps(details),
                    "updated_at": now_ts,
                },
            )

    while True:
        try:
            async with engine.begin() as conn:
                if conn.dialect.name == "postgresql":
                    await conn.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
                already = (
                    await conn.execute(
                        text("SELECT 1 FROM schema_migrations WHERE version = '006'")
                    )
                ).first()
                if already is not None:
                    return False
                batch = await _backfill_incident_alerts_batch(
                    conn,
                    cursor_id=cursor_id,
                    batch_size=effective_batch_size,
                    has_alerts_table=has_alerts,
                )
                if batch["row_count"] == 0:
                    break

                next_cursor_id = int(batch["last_id"])
                next_processed = processed_rows + int(batch["row_count"])
                next_failed = failed_rows + int(batch["failed_rows"])
                next_details = _merge_checkpoint_details(details, batch)

                await conn.execute(
                    text(
                        "UPDATE migration_checkpoints "
                        "SET cursor_id = :cursor_id, processed_rows = :processed_rows, "
                        "failed_rows = :failed_rows, details_json = :details_json, "
                        "status = 'in_progress', last_error = NULL, updated_at = :updated_at "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {
                        "cursor_id": next_cursor_id,
                        "processed_rows": next_processed,
                        "failed_rows": next_failed,
                        "details_json": json.dumps(next_details),
                        "updated_at": _checkpoint_timestamp(conn.dialect.name),
                        "task": MIGRATION_006_TASK_NAME,
                    },
                )
            cursor_id = next_cursor_id
            processed_rows = next_processed
            failed_rows = next_failed
            details = next_details
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"[:500]
            try:
                async with engine.begin() as err_conn:
                    await err_conn.execute(
                        text(
                            "UPDATE migration_checkpoints "
                            "SET status = 'failed', last_error = :last_error, "
                            "updated_at = :updated_at "
                            "WHERE migration_version = '006' AND task_name = :task"
                        ),
                        {
                            "last_error": err_msg,
                            "updated_at": _checkpoint_timestamp(err_conn.dialect.name),
                            "task": MIGRATION_006_TASK_NAME,
                        },
                    )
            except Exception:
                logger.warning(
                    "Could not persist failed checkpoint state for Migration 006",
                    exc_info=True,
                )
            logger.error(
                "Migration 006 incident_alerts backfill failed at cursor_id=%s",
                cursor_id,
                exc_info=True,
            )
            raise

    final_status = "completed_with_unresolved" if failed_rows > 0 else "completed"
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        already = (
            await conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = '006'")
            )
        ).first()
        if already is not None:
            return False
        await conn.execute(
            text(
                "UPDATE migration_checkpoints "
                "SET status = :status, cursor_id = :cursor_id, total_rows = :total_rows, "
                "processed_rows = :processed_rows, failed_rows = :failed_rows, "
                "details_json = :details_json, last_error = NULL, updated_at = :updated_at "
                "WHERE migration_version = '006' AND task_name = :task"
            ),
            {
                "status": final_status,
                "cursor_id": cursor_id,
                "total_rows": total_rows,
                "processed_rows": processed_rows,
                "failed_rows": failed_rows,
                "details_json": json.dumps(details),
                "updated_at": _checkpoint_timestamp(conn.dialect.name),
                "task": MIGRATION_006_TASK_NAME,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO schema_migrations(version, applied_at) "
                "VALUES (:version, :applied_at)"
            ),
            {"version": "006", "applied_at": _migration_timestamp()},
        )
    if failed_rows > 0:
        logger.warning(
            "Migration 006 completed with %d malformed incident row(s) recorded in migration_checkpoints",
            failed_rows,
        )
    return True


class _CameraCredentialMigrationError(RuntimeError):
    """Internal rollback signal carrying structured failure state for 007/027."""

    def __init__(
        self,
        message: str,
        *,
        failed_camera_ids: list[int],
        total_rows: int,
        processed_rows: int,
        cursor_id: int,
        last_error: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.failed_camera_ids = failed_camera_ids
        self.total_rows = total_rows
        self.processed_rows = processed_rows
        self.cursor_id = cursor_id
        self.last_error = last_error
        self.details = details or {}


async def _upsert_migration_checkpoint(
    connection,
    *,
    migration_version: str,
    task_name: str,
    status: str,
    cursor_id: int,
    total_rows: int,
    processed_rows: int,
    failed_rows: int,
    details: dict[str, Any],
    last_error: str | None = None,
) -> None:
    """Insert or update a ``migration_checkpoints`` row idempotently."""
    now_ts = _checkpoint_timestamp(connection.dialect.name)
    existing = (
        await connection.execute(
            text(
                "SELECT id FROM migration_checkpoints "
                "WHERE migration_version = :version AND task_name = :task"
            ),
            {"version": migration_version, "task": task_name},
        )
    ).first()
    params = {
        "version": migration_version,
        "task": task_name,
        "status": status,
        "cursor_id": cursor_id,
        "total_rows": total_rows,
        "processed_rows": processed_rows,
        "failed_rows": failed_rows,
        "details_json": json.dumps(details),
        "last_error": last_error,
        "updated_at": now_ts,
    }
    if existing is None:
        await connection.execute(
            text(
                "INSERT INTO migration_checkpoints "
                "(migration_version, task_name, status, cursor_id, total_rows, "
                "processed_rows, failed_rows, details_json, last_error, updated_at) "
                "VALUES (:version, :task, :status, :cursor_id, :total_rows, "
                ":processed_rows, :failed_rows, :details_json, :last_error, :updated_at)"
            ),
            params,
        )
    else:
        await connection.execute(
            text(
                "UPDATE migration_checkpoints "
                "SET status = :status, cursor_id = :cursor_id, total_rows = :total_rows, "
                "processed_rows = :processed_rows, failed_rows = :failed_rows, "
                "details_json = :details_json, last_error = :last_error, updated_at = :updated_at "
                "WHERE migration_version = :version AND task_name = :task"
            ),
            params,
        )


async def _migrate_007_camera_credentials(engine: AsyncEngine) -> bool:
    """Atomic, resumable camera credential encryption migration (Migration 007).

    Fixes Finding F-05: never silently skips failed camera rows or marks ``007``
    applied while any RTSP row remains unprotected. On any per-row failure or
    failed postcondition, rolls back partial row mutations, persists a ``failed``
    checkpoint with ``failed_camera_ids`` in ``migration_checkpoints``, leaves
    ``007`` out of ``schema_migrations``, and raises ``RuntimeError``.
    """
    async with engine.begin() as prep_conn:
        if prep_conn.dialect.name == "postgresql":
            await prep_conn.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        already = (
            await prep_conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = '007'")
            )
        ).first()
        if already is not None:
            return False

        await prep_conn.run_sync(
            lambda sync: MigrationCheckpoint.__table__.create(sync, checkfirst=True)
        )
        tables = await _table_names(prep_conn)
        if "cameras" in tables:
            camera_columns = await _column_names(prep_conn, "cameras")
            if "source_fingerprint" not in camera_columns:
                await prep_conn.exec_driver_sql(
                    "ALTER TABLE cameras ADD COLUMN source_fingerprint VARCHAR(64)"
                )

    try:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '007'")
                )
            ).first()
            if already is not None:
                return False

            tables = await _table_names(connection)
            if "cameras" not in tables:
                await _upsert_migration_checkpoint(
                    connection,
                    migration_version="007",
                    task_name=MIGRATION_007_TASK_NAME,
                    status="completed",
                    cursor_id=0,
                    total_rows=0,
                    processed_rows=0,
                    failed_rows=0,
                    details={"failed_camera_ids": [], "migrated_rows": 0},
                    last_error=None,
                )
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "007", "applied_at": _migration_timestamp()},
                )
                return True

            camera_rows = (
                await connection.execute(
                    text(
                        "SELECT id, source_type, source_uri FROM cameras ORDER BY id"
                    )
                )
            ).fetchall()

            total_rows = len(camera_rows)
            processed_rows = 0
            migrated_rows = 0
            cursor_id = 0
            failed_camera_ids: list[int] = []
            last_error: str | None = None

            for row in camera_rows:
                camera_id = int(row[0])
                source_type = row[1]
                stored_uri = row[2]
                cursor_id = camera_id
                try:
                    plain_uri = reveal_camera_uri(stored_uri)
                    if is_camera_uri_protected(stored_uri, source_type):
                        protected_uri = stored_uri
                    else:
                        protected_uri = protect_camera_uri(plain_uri, source_type)
                    fingerprint = camera_source_fingerprint(plain_uri, source_type)
                    if not is_camera_uri_protected(protected_uri, source_type) or not fingerprint:
                        raise ValueError("Camera credential protection post-check failed")
                except Exception as exc:
                    failed_camera_ids.append(camera_id)
                    last_error = redact_credentials_in_text(
                        f"camera_id={camera_id}: {type(exc).__name__}: {exc}"
                    )[:500]
                    logger.error(
                        "Migration 007 failed to protect credentials for camera %s (%s)",
                        camera_id,
                        type(exc).__name__,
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
                processed_rows += 1
                migrated_rows += 1

            if failed_camera_ids:
                raise _CameraCredentialMigrationError(
                    f"Migration 007 failed for {len(failed_camera_ids)} camera(s): "
                    f"{failed_camera_ids[:20]}",
                    failed_camera_ids=failed_camera_ids,
                    total_rows=total_rows,
                    processed_rows=processed_rows,
                    cursor_id=cursor_id,
                    last_error=last_error
                    or f"{len(failed_camera_ids)} camera(s) failed credential protection",
                    details={
                        "failed_camera_ids": failed_camera_ids,
                        "migrated_rows": 0,
                    },
                )

            await connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_cameras_source_fingerprint "
                "ON cameras(source_fingerprint)"
            )

            # Mandatory postcondition: 100% of RTSP rows must be protected & fingerprinted.
            unprotected = await connection.run_sync(scan_unprotected_camera_uris_sync)
            if unprotected:
                unprotected_ids = [int(item["camera_id"]) for item in unprotected]
                raise _CameraCredentialMigrationError(
                    f"Migration 007 postcondition failed: {len(unprotected_ids)} RTSP camera(s) "
                    f"remain unprotected: {unprotected_ids[:20]}",
                    failed_camera_ids=unprotected_ids,
                    total_rows=total_rows,
                    processed_rows=processed_rows,
                    cursor_id=cursor_id,
                    last_error=(
                        f"postcondition_failed: {len(unprotected_ids)} unprotected RTSP camera(s)"
                    ),
                    details={
                        "failed_camera_ids": unprotected_ids,
                        "unprotected_cameras": unprotected[:100],
                    },
                )

            await _upsert_migration_checkpoint(
                connection,
                migration_version="007",
                task_name=MIGRATION_007_TASK_NAME,
                status="completed",
                cursor_id=cursor_id,
                total_rows=total_rows,
                processed_rows=processed_rows,
                failed_rows=0,
                details={
                    "failed_camera_ids": [],
                    "migrated_rows": migrated_rows,
                },
                last_error=None,
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "007", "applied_at": _migration_timestamp()},
            )
            return True
    except _CameraCredentialMigrationError as exc:
        try:
            async with engine.begin() as err_conn:
                await _upsert_migration_checkpoint(
                    err_conn,
                    migration_version="007",
                    task_name=MIGRATION_007_TASK_NAME,
                    status="failed",
                    cursor_id=exc.cursor_id,
                    total_rows=exc.total_rows,
                    processed_rows=exc.processed_rows,
                    failed_rows=len(exc.failed_camera_ids),
                    details=exc.details,
                    last_error=exc.last_error,
                )
        except Exception:
            logger.warning(
                "Could not persist failed checkpoint state for Migration 007",
                exc_info=True,
            )
        raise RuntimeError(str(exc)) from exc
    except Exception as exc:
        err_msg = redact_credentials_in_text(f"{type(exc).__name__}: {exc}")[:500]
        try:
            async with engine.begin() as err_conn:
                await _upsert_migration_checkpoint(
                    err_conn,
                    migration_version="007",
                    task_name=MIGRATION_007_TASK_NAME,
                    status="failed",
                    cursor_id=0,
                    total_rows=0,
                    processed_rows=0,
                    failed_rows=1,
                    details={"failed_camera_ids": []},
                    last_error=err_msg,
                )
        except Exception:
            logger.warning(
                "Could not persist failed checkpoint state for Migration 007",
                exc_info=True,
            )
        raise


async def _migrate_027_verify_camera_credentials(engine: AsyncEngine) -> bool:
    """Post-007 camera credential audit & remediation migration (Migration 027).

    Catches legacy installations that already recorded ``007`` in
    ``schema_migrations`` from older Sentinel builds while still storing
    plaintext RTSP credentials or missing ``source_fingerprint`` values.
    Atomically encrypts remaining unprotected rows, verifies the postcondition,
    and records checkpoint state in ``migration_checkpoints``. If any row cannot
    be protected, persists ``status='unresolved'`` (blocking ``/api/ready``) and
    raises ``RuntimeError`` without marking ``027`` applied.
    """
    async with engine.begin() as prep_conn:
        if prep_conn.dialect.name == "postgresql":
            await prep_conn.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        already = (
            await prep_conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = '027'")
            )
        ).first()
        if already is not None:
            return False

        await prep_conn.run_sync(
            lambda sync: MigrationCheckpoint.__table__.create(sync, checkfirst=True)
        )
        tables = await _table_names(prep_conn)
        if "cameras" in tables:
            camera_columns = await _column_names(prep_conn, "cameras")
            if "source_fingerprint" not in camera_columns:
                await prep_conn.exec_driver_sql(
                    "ALTER TABLE cameras ADD COLUMN source_fingerprint VARCHAR(64)"
                )

    try:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '027'")
                )
            ).first()
            if already is not None:
                return False

            tables = await _table_names(connection)
            if "cameras" not in tables:
                await _upsert_migration_checkpoint(
                    connection,
                    migration_version="027",
                    task_name=MIGRATION_027_TASK_NAME,
                    status="completed",
                    cursor_id=0,
                    total_rows=0,
                    processed_rows=0,
                    failed_rows=0,
                    details={"repaired_camera_ids": [], "failed_camera_ids": []},
                    last_error=None,
                )
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "027", "applied_at": _migration_timestamp()},
                )
                return True

            unprotected = await connection.run_sync(scan_unprotected_camera_uris_sync)
            target_ids = [int(item["camera_id"]) for item in unprotected]
            repaired_camera_ids: list[int] = []
            failed_camera_ids: list[int] = []
            last_error: str | None = None
            cursor_id = 0

            if target_ids:
                rows = (
                    await connection.execute(
                        text(
                            "SELECT id, source_type, source_uri FROM cameras "
                            "WHERE id IN :ids ORDER BY id"
                        ).bindparams(bindparam("ids", expanding=True)),
                        {"ids": target_ids},
                    )
                ).fetchall()

                for row in rows:
                    camera_id = int(row[0])
                    source_type = row[1]
                    stored_uri = row[2]
                    cursor_id = camera_id
                    try:
                        plain_uri = reveal_camera_uri(stored_uri)
                        if is_camera_uri_protected(stored_uri, source_type):
                            protected_uri = stored_uri
                        else:
                            protected_uri = protect_camera_uri(plain_uri, source_type)
                        fingerprint = camera_source_fingerprint(plain_uri, source_type)
                        if not is_camera_uri_protected(protected_uri, source_type) or not fingerprint:
                            raise ValueError("Camera credential protection post-check failed")
                    except Exception as exc:
                        failed_camera_ids.append(camera_id)
                        last_error = redact_credentials_in_text(
                            f"camera_id={camera_id}: {type(exc).__name__}: {exc}"
                        )[:500]
                        logger.error(
                            "Migration 027 could not protect credentials for camera %s (%s)",
                            camera_id,
                            type(exc).__name__,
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
                    repaired_camera_ids.append(camera_id)

                await connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_cameras_source_fingerprint "
                    "ON cameras(source_fingerprint)"
                )

            remaining = await connection.run_sync(scan_unprotected_camera_uris_sync)
            unresolved_ids = sorted(
                set(failed_camera_ids) | {int(item["camera_id"]) for item in remaining}
            )
            if unresolved_ids:
                raise _CameraCredentialMigrationError(
                    f"Migration 027 left {len(unresolved_ids)} unresolved camera credential(s): "
                    f"{unresolved_ids[:20]}",
                    failed_camera_ids=unresolved_ids,
                    total_rows=len(target_ids),
                    processed_rows=len(repaired_camera_ids),
                    cursor_id=cursor_id,
                    last_error=last_error
                    or f"{len(unresolved_ids)} camera(s) remain unprotected after audit",
                    details={
                        "failed_camera_ids": unresolved_ids,
                        "repaired_camera_ids": [],
                        "unprotected_cameras": remaining[:100],
                    },
                )

            await _upsert_migration_checkpoint(
                connection,
                migration_version="027",
                task_name=MIGRATION_027_TASK_NAME,
                status="completed",
                cursor_id=cursor_id,
                total_rows=len(target_ids),
                processed_rows=len(repaired_camera_ids),
                failed_rows=0,
                details={
                    "repaired_camera_ids": repaired_camera_ids,
                    "failed_camera_ids": [],
                },
                last_error=None,
            )
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": "027", "applied_at": _migration_timestamp()},
            )
            return True
    except _CameraCredentialMigrationError as exc:
        try:
            async with engine.begin() as err_conn:
                await _upsert_migration_checkpoint(
                    err_conn,
                    migration_version="027",
                    task_name=MIGRATION_027_TASK_NAME,
                    status="unresolved",
                    cursor_id=exc.cursor_id,
                    total_rows=exc.total_rows,
                    processed_rows=exc.processed_rows,
                    failed_rows=len(exc.failed_camera_ids),
                    details=exc.details,
                    last_error=exc.last_error,
                )
        except Exception:
            logger.warning(
                "Could not persist unresolved checkpoint state for Migration 027",
                exc_info=True,
            )
        raise RuntimeError(str(exc)) from exc
    except Exception as exc:
        err_msg = redact_credentials_in_text(f"{type(exc).__name__}: {exc}")[:500]
        try:
            async with engine.begin() as err_conn:
                await _upsert_migration_checkpoint(
                    err_conn,
                    migration_version="027",
                    task_name=MIGRATION_027_TASK_NAME,
                    status="unresolved",
                    cursor_id=0,
                    total_rows=0,
                    processed_rows=0,
                    failed_rows=1,
                    details={"failed_camera_ids": [], "repaired_camera_ids": []},
                    last_error=err_msg,
                )
        except Exception:
            logger.warning(
                "Could not persist unresolved checkpoint state for Migration 027",
                exc_info=True,
            )
        raise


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
            is_pg = connection.dialect.name == "postgresql"
            false_lit = "FALSE" if is_pg else "0"
            true_lit = "TRUE" if is_pg else "1"
            user_columns = await _column_names(connection, "users")
            if "is_platform_admin" not in user_columns:
                await connection.exec_driver_sql(
                    f"ALTER TABLE users ADD COLUMN is_platform_admin BOOLEAN NOT NULL DEFAULT {false_lit}"
                )
            if "token_version" not in user_columns:
                await connection.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"
                )
            await connection.run_sync(
                lambda sync: AuthSession.__table__.create(sync, checkfirst=True)
            )
            await connection.exec_driver_sql(
                f"""
                UPDATE users
                SET is_platform_admin = {true_lit}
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
            dt_type = (
                "TIMESTAMPTZ"
                if connection.dialect.name == "postgresql"
                else "DATETIME"
            )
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
                    f"ALTER TABLE alert_notifications ADD COLUMN next_attempt_at {dt_type}"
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
            applied.add("005")

        if set(MIGRATION_VERSIONS).issubset(applied):
            return applied_now

    if "006" not in applied:
        if await _migrate_006_incident_alerts_resumable(engine):
            applied_now.append("006")
            applied.add("006")

    if "007" not in applied:
        if await _migrate_007_camera_credentials(engine):
            applied_now.append("007")
            applied.add("007")

    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
        result = await connection.execute(text("SELECT version FROM schema_migrations"))
        applied = {row[0] for row in result}
        tables = await _table_names(connection)

        if "008" not in applied:
            dt_type = (
                "TIMESTAMPTZ"
                if connection.dialect.name == "postgresql"
                else "DATETIME"
            )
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
                    f"ALTER TABLE alert_clips ADD COLUMN finalized_at {dt_type}"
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
            is_pg = connection.dialect.name == "postgresql"
            false_lit = "FALSE" if is_pg else "0"
            true_lit = "TRUE" if is_pg else "1"
            user_columns = await _column_names(connection, "users")
            if "password_change_required" not in user_columns:
                await connection.exec_driver_sql(
                    f"ALTER TABLE users ADD COLUMN password_change_required BOOLEAN NOT NULL DEFAULT {false_lit}"
                )
            # Existing system administrators predate temporary-password
            # tracking. Require one deliberate rotation after this upgrade so
            # a legacy appliance password cannot silently remain in service.
            await connection.exec_driver_sql(
                f"""
                UPDATE users
                SET password_change_required = {true_lit}
                WHERE is_platform_admin = {true_lit}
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
            ("025", _migrate_025_face_embedding_metadata),
            ("026", _migrate_026_face_pad_policy),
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
                applied.add(version)

    if "027" not in applied:
        if await _migrate_027_verify_camera_credentials(engine):
            applied_now.append("027")
            applied.add("027")

    if "028" not in applied:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already_028 = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '028'")
                )
            ).first()
            if already_028 is None:
                await _migrate_028_federated_dp_accountant(connection)
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "028", "applied_at": _migration_timestamp()},
                )
                applied_now.append("028")
        applied.add("028")

    if "029" not in applied:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already_029 = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '029'")
                )
            ).first()
            if already_029 is None:
                await _migrate_029_mesh_fencing_and_handoff(connection)
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "029", "applied_at": _migration_timestamp()},
                )
                applied_now.append("029")
        applied.add("029")

    if "030" not in applied:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already_030 = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '030'")
                )
            ).first()
            if already_030 is None:
                await _migrate_030_ota_anti_rollback_and_staging(connection)
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "030", "applied_at": _migration_timestamp()},
                )
                applied_now.append("030")
        applied.add("030")

    if "031" not in applied:
        async with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(73910421)")
            already_031 = (
                await connection.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = '031'")
                )
            ).first()
            if already_031 is None:
                await _migrate_031_schema_hardening_constraints(connection)
                await connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:version, :applied_at)"
                    ),
                    {"version": "031", "applied_at": _migration_timestamp()},
                )
                applied_now.append("031")
        applied.add("031")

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
    is_pg = connection.dialect.name == "postgresql"
    dt_type = "TIMESTAMPTZ" if is_pg else "DATETIME"
    if "alerts" in tables:
        alert_columns = await _column_names(connection, "alerts")
        if "evidence_protected_at" not in alert_columns:
            await connection.exec_driver_sql(
                f"ALTER TABLE alerts ADD COLUMN evidence_protected_at {dt_type}"
            )
        await connection.execute(
            text(
                "UPDATE alerts SET evidence_protected_at = :now "
                "WHERE status = 'escalated' AND evidence_protected_at IS NULL"
            ),
            {"now": _checkpoint_timestamp(connection.dialect.name)},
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
        if is_pg:
            await connection.exec_driver_sql(
                "SELECT setval("
                "pg_get_serial_sequence('merkle_audit_blocks', 'id'), "
                "COALESCE((SELECT MAX(id) FROM merkle_audit_blocks), 1), "
                "(SELECT COUNT(*) > 0 FROM merkle_audit_blocks)"
                ")"
            )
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
    is_pg = connection.dialect.name == "postgresql"
    if not is_pg:
        await connection.exec_driver_sql("PRAGMA secure_delete=ON")
    await connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS maintenance_flags ("
        "key VARCHAR(64) PRIMARY KEY, created_at VARCHAR(40) NOT NULL)"
    )
    # Schedule VACUUM after 012 only when legacy non-empty known_faces embeddings existed.
    if "known_faces" in tables:
        len_fn = "octet_length" if is_pg else "length"
        has_legacy_blobs = (
            await connection.exec_driver_sql(
                f"SELECT 1 FROM known_faces WHERE {len_fn}(embedding) > 0 LIMIT 1"
            )
        ).first() is not None
        if has_legacy_blobs:
            flag_sql = (
                "INSERT INTO maintenance_flags(key, created_at) "
                "VALUES ('vacuum_after_012', :now) "
                "ON CONFLICT (key) DO NOTHING"
                if is_pg
                else "INSERT OR IGNORE INTO maintenance_flags(key, created_at) "
                "VALUES ('vacuum_after_012', :now)"
            )
            await connection.execute(
                text(flag_sql),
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
        true_lit = "TRUE" if is_pg else "1"
        expires_dt = datetime.now(timezone.utc) + timedelta(days=30)
        expires_param: datetime | str = expires_dt if is_pg else expires_dt.isoformat()
        await connection.execute(
            text(
                f"UPDATE known_faces SET legacy_unverified = {true_lit}, "
                "enrollment_status = 'needs_reenrollment', "
                f"expires_at = CASE WHEN alert_on_sight = {true_lit} THEN :expires ELSE expires_at END"
            ),
            {"expires": expires_param},
        )
    # Legacy 512-d InsightFace embeddings were plaintext biometric data. They are
    # never read again; overwrite them so secure_delete zeroes the old pages.
    if is_pg:
        await connection.exec_driver_sql(
            "UPDATE known_faces SET embedding = '\\x'::bytea WHERE octet_length(embedding) > 0"
        )
    else:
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
            idx["name"]
            for idx in inspect(sync).get_indexes(table_name)
            if idx.get("name") and not str(idx["name"]).startswith("sqlite_autoindex_")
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


async def _migrate_025_face_embedding_metadata(connection) -> None:
    """Version face embedding dimension, encryption AAD metadata, and active model state."""
    for model in (KnownFaceSample, FaceSuppressionTemplate, FaceSettings):
        await _add_missing_columns(connection, model)

    tables = await _table_names(connection)
    if "known_face_samples" in tables:
        await connection.exec_driver_sql(
            "UPDATE known_face_samples SET embedding_dim = 128 WHERE embedding_dim IS NULL"
        )
        await connection.exec_driver_sql(
            "UPDATE known_face_samples SET encryption_version = 'v1' "
            "WHERE encryption_version IS NULL OR encryption_version = ''"
        )
    if "face_suppression_templates" in tables:
        await connection.exec_driver_sql(
            "UPDATE face_suppression_templates SET embedding_dim = 128 WHERE embedding_dim IS NULL"
        )
        await connection.exec_driver_sql(
            "UPDATE face_suppression_templates SET encryption_version = 'v1' "
            "WHERE encryption_version IS NULL OR encryption_version = ''"
        )
    if "face_settings" in tables:
        await connection.exec_driver_sql(
            "UPDATE face_settings SET active_embedding_model = 'sface-2021dec' "
            "WHERE active_embedding_model IS NULL OR active_embedding_model = ''"
        )


async def _migrate_026_face_pad_policy(connection) -> None:
    """Add FaceSettings PAD policy columns and backfill fail-closed defaults."""
    await _add_missing_columns(connection, FaceSettings)
    tables = await _table_names(connection)
    if "face_settings" in tables:
        await connection.exec_driver_sql(
            "UPDATE face_settings SET pad_policy = 'required' "
            "WHERE pad_policy IS NULL OR pad_policy = ''"
        )
        await connection.exec_driver_sql(
            "UPDATE face_settings SET pad_ir_policy = 'abstain_block' "
            "WHERE pad_ir_policy IS NULL OR pad_ir_policy = ''"
        )


async def _migrate_028_federated_dp_accountant(connection) -> None:
    """Create durable DP privacy accountant, site key, and participant tables and backfill spent epsilon."""
    for model in (
        DPFederatedRound,
        DPPrivacyAccountant,
        FederatedSiteKey,
        DPFederatedRoundParticipant,
    ):
        await connection.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))

    tables = await _table_names(connection)
    if "dp_federated_rounds" not in tables:
        return

    rows = (
        await connection.execute(
            text(
                "SELECT tenant_id, COALESCE(SUM(epsilon_spent), 0.0) AS spent_eps, "
                "COUNT(*) AS round_count, COALESCE(MIN(delta_target), 1e-5) AS delta_target "
                "FROM dp_federated_rounds GROUP BY tenant_id"
            )
        )
    ).fetchall()

    now = _checkpoint_timestamp(connection.dialect.name)
    for tenant_id, spent_eps, round_count, delta_target in rows:
        params = {
            "tenant_id": int(tenant_id),
            "max_epsilon_budget": 10.0,
            "cumulative_epsilon": float(spent_eps or 0.0),
            "delta_target": float(delta_target or 1e-5),
            "round_counter": int(round_count or 0),
            "active_round_nonce": secrets.token_hex(16),
            "used_nonces_json": "[]",
            "updated_at": now,
        }
        if connection.dialect.name == "postgresql":
            await connection.execute(
                text(
                    "INSERT INTO dp_privacy_accountants "
                    "(tenant_id, max_epsilon_budget, cumulative_epsilon, delta_target, "
                    "round_counter, active_round_nonce, used_nonces_json, updated_at) "
                    "VALUES (:tenant_id, :max_epsilon_budget, :cumulative_epsilon, :delta_target, "
                    ":round_counter, :active_round_nonce, :used_nonces_json, :updated_at) "
                    "ON CONFLICT (tenant_id) DO NOTHING"
                ),
                params,
            )
        else:
            await connection.execute(
                text(
                    "INSERT OR IGNORE INTO dp_privacy_accountants "
                    "(tenant_id, max_epsilon_budget, cumulative_epsilon, delta_target, "
                    "round_counter, active_round_nonce, used_nonces_json, updated_at) "
                    "VALUES (:tenant_id, :max_epsilon_budget, :cumulative_epsilon, :delta_target, "
                    ":round_counter, :active_round_nonce, :used_nonces_json, :updated_at)"
                ),
                params,
            )


async def _migrate_029_mesh_fencing_and_handoff(connection) -> None:
    """Add durable quorum-fencing and two-phase stream handoff columns to mesh tables."""
    for model in (MeshNode, MeshStreamLease):
        await _add_missing_columns(connection, model)

    tables = await _table_names(connection)
    if "mesh_nodes" in tables:
        await connection.exec_driver_sql(
            "UPDATE mesh_nodes SET current_term = 0 WHERE current_term IS NULL"
        )
        await connection.exec_driver_sql(
            "UPDATE mesh_nodes SET fencing_token = 0 WHERE fencing_token IS NULL"
        )
    if "mesh_stream_leases" in tables:
        await connection.exec_driver_sql(
            "UPDATE mesh_stream_leases SET fencing_token = 0 WHERE fencing_token IS NULL"
        )
        await connection.exec_driver_sql(
            "UPDATE mesh_stream_leases SET handoff_status = 'active' "
            "WHERE handoff_status IS NULL OR handoff_status = ''"
        )


async def _migrate_030_ota_anti_rollback_and_staging(connection) -> None:
    """Create durable ota_anti_rollback_state table, add OTA staging columns, and backfill sequence watermarks."""
    for model in (FleetOTABundle, OTAAntiRollbackState):
        await connection.run_sync(
            lambda sync, m=model: m.__table__.create(sync, checkfirst=True)
        )

    await _add_missing_columns(connection, FleetOTABundle)

    tables = await _table_names(connection)
    if "fleet_ota_bundles" not in tables:
        return

    false_lit = "FALSE" if connection.dialect.name == "postgresql" else "0"
    await connection.exec_driver_sql(
        f"UPDATE fleet_ota_bundles SET artifact_verified = {false_lit} "
        "WHERE artifact_verified IS NULL"
    )

    max_rows = (
        await connection.execute(
            text(
                "SELECT tenant_id, COALESCE(MAX(ota_sequence), 0) AS max_seq "
                "FROM fleet_ota_bundles GROUP BY tenant_id"
            )
        )
    ).fetchall()

    now = _checkpoint_timestamp(connection.dialect.name)
    for tenant_id, max_seq in max_rows:
        active_rows = (
            await connection.execute(
                text(
                    "SELECT id, ota_sequence FROM fleet_ota_bundles "
                    "WHERE tenant_id = :tenant_id "
                    "AND status IN ('canary_active', 'rolled_out') "
                    "ORDER BY ota_sequence DESC, id DESC LIMIT 2"
                ),
                {"tenant_id": int(tenant_id)},
            )
        ).fetchall()
        active_bundle_id = int(active_rows[0][0]) if active_rows else None
        active_sequence = int(active_rows[0][1]) if active_rows else 0
        previous_bundle_id = int(active_rows[1][0]) if len(active_rows) > 1 else None

        params = {
            "tenant_id": int(tenant_id),
            "highest_verified_sequence": int(max_seq or 0),
            "active_sequence": active_sequence,
            "active_bundle_id": active_bundle_id,
            "previous_bundle_id": previous_bundle_id,
            "updated_at": now,
        }
        if connection.dialect.name == "postgresql":
            await connection.execute(
                text(
                    "INSERT INTO ota_anti_rollback_state "
                    "(tenant_id, highest_verified_sequence, active_sequence, "
                    "active_bundle_id, previous_bundle_id, updated_at) "
                    "VALUES (:tenant_id, :highest_verified_sequence, :active_sequence, "
                    ":active_bundle_id, :previous_bundle_id, :updated_at) "
                    "ON CONFLICT (tenant_id) DO NOTHING"
                ),
                params,
            )
        else:
            await connection.execute(
                text(
                    "INSERT OR IGNORE INTO ota_anti_rollback_state "
                    "(tenant_id, highest_verified_sequence, active_sequence, "
                    "active_bundle_id, previous_bundle_id, updated_at) "
                    "VALUES (:tenant_id, :highest_verified_sequence, :active_sequence, "
                    ":active_bundle_id, :previous_bundle_id, :updated_at)"
                ),
                params,
            )


async def _has_unique_columns(connection, table: str, cols: list[str]) -> bool:
    def _check(sync) -> bool:
        inspector = inspect(sync)
        for constraint in inspector.get_unique_constraints(table):
            if constraint.get("column_names") == cols:
                return True
        for index in inspector.get_indexes(table):
            if index.get("unique") and index.get("column_names") == cols:
                return True
        if sync.dialect.name == "sqlite":
            idx_rows = sync.exec_driver_sql(f'PRAGMA index_list("{table}")').fetchall()
            for row in idx_rows:
                # row = (seq, name, unique, origin, partial)
                idx_name = row[1]
                is_unique = bool(row[2])
                if not is_unique:
                    continue
                info_rows = sync.exec_driver_sql(f'PRAGMA index_info("{idx_name}")').fetchall()
                idx_cols = [info[2] for info in sorted(info_rows, key=lambda r: r[0])]
                if idx_cols == cols:
                    return True
        return False

    return await connection.run_sync(_check)


async def _drop_single_column_unique(connection, model, column_name: str) -> None:
    """Replace a legacy global UNIQUE(column_name) constraint with tenant-scoped schema."""
    table_name = model.__table__.name
    is_pg = connection.dialect.name == "postgresql"
    if not await _has_unique_columns(connection, table_name, [column_name]):
        return

    if is_pg:
        constraint_names = await connection.run_sync(
            lambda sync: [
                c["name"]
                for c in inspect(sync).get_unique_constraints(table_name)
                if c.get("name") and c.get("column_names") == [column_name]
            ]
        )
        for cname in constraint_names:
            await connection.exec_driver_sql(
                f'ALTER TABLE {table_name} DROP CONSTRAINT IF EXISTS "{cname}"'
            )
        index_names = await connection.run_sync(
            lambda sync: [
                idx["name"]
                for idx in inspect(sync).get_indexes(table_name)
                if idx.get("name")
                and idx.get("unique")
                and idx.get("column_names") == [column_name]
            ]
        )
        for iname in index_names:
            await connection.exec_driver_sql(f'DROP INDEX IF EXISTS "{iname}"')
    else:
        existing_cols = await _column_names(connection, table_name)
        cols_csv = ", ".join(
            col.name for col in model.__table__.columns if col.name in existing_cols
        )
        await _widen_sqlite_column_by_rebuild(
            connection,
            model,
            cols_csv,
            backup_suffix="legacy_031",
        )


async def _migrate_031_schema_hardening_constraints(connection) -> None:
    """Additive schema hardening: BigInteger sizes, Text secret columns, and tenant-scoped uniques."""
    tables = await _table_names(connection)
    is_pg = connection.dialect.name == "postgresql"

    if is_pg:
        alterations = (
            ("alert_clips", "size_bytes", "BIGINT"),
            ("archived_clips", "file_size_bytes", "BIGINT"),
            ("fleet_ota_bundles", "artifact_size_bytes", "BIGINT"),
            ("s3_archive_configs", "secret_access_key_enc", "TEXT"),
            ("ha_bridge_configs", "mqtt_password_enc", "TEXT"),
        )
        for table_name, col_name, col_type in alterations:
            if table_name in tables and col_name in await _column_names(connection, table_name):
                await connection.exec_driver_sql(
                    f"ALTER TABLE {table_name} ALTER COLUMN {col_name} TYPE {col_type}"
                )
    else:
        # Ensure S3ArchiveConfig / HABridgeConfig tables have expected columns if present.
        for model in (S3ArchiveConfig, HABridgeConfig):
            if model.__table__.name in tables:
                await _add_missing_columns(connection, model)

    if "installed_plugins" in tables:
        await _drop_single_column_unique(connection, InstalledPlugin, "plugin_id")
    if "mesh_nodes" in tables:
        await _drop_single_column_unique(connection, MeshNode, "node_id")
    if "fleet_ota_bundles" in tables:
        await _drop_single_column_unique(connection, FleetOTABundle, "bundle_id")

    unique_specs = (
        ("installed_plugins", "uq_installed_plugins_tenant_plugin", ["tenant_id", "plugin_id"]),
        ("mesh_nodes", "uq_mesh_nodes_tenant_node", ["tenant_id", "node_id"]),
        ("fleet_ota_bundles", "uq_fleet_ota_bundles_tenant_bundle", ["tenant_id", "bundle_id"]),
        ("merkle_epoch_seals", "uq_merkle_epoch_seals_tenant_epoch", ["tenant_id", "epoch_index"]),
        ("sso_identity_links", "uq_sso_identity_links_provider_sub", ["provider_id", "external_sub"]),
        ("vehicles_of_interest", "uq_vehicles_of_interest_tenant_plate", ["tenant_id", "plate_text"]),
        ("mesh_stream_leases", "uq_mesh_stream_leases_camera", ["camera_id"]),
        (
            "camera_topology_edges",
            "uq_camera_topology_edges_tenant_from_to",
            ["tenant_id", "from_camera_id", "to_camera_id"],
        ),
    )
    for table_name, index_name, cols in unique_specs:
        if table_name not in tables:
            continue
        existing_cols = await _column_names(connection, table_name)
        if not all(col in existing_cols for col in cols):
            continue
        if await _has_unique_columns(connection, table_name, cols):
            continue
        cols_sql = ", ".join(cols)
        await connection.exec_driver_sql(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {index_name} ON {table_name}({cols_sql})"
        )

    # Ensure tables exist cleanly on partially initialized DBs.
    for model in (
        InstalledPlugin,
        MeshNode,
        MeshStreamLease,
        MerkleEpochSeal,
        SSOIdentityLink,
        VehicleOfInterest,
        CameraTopologyEdge,
    ):
        await connection.run_sync(
            lambda sync, m=model: m.__table__.create(sync, checkfirst=True)
        )
