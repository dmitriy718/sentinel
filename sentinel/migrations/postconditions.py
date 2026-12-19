"""Post-migration verification postconditions and safe resumable backfill repair."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from sentinel.migrations.runner import (
    MIGRATION_006_BATCH_SIZE,
    MIGRATION_006_MAX_TRACKED_ERRORS,
    MIGRATION_006_MAX_TRACKED_MALFORMED,
    MIGRATION_006_TASK_NAME,
    _checkpoint_timestamp,
    _column_length,
    _column_names,
    _insert_incident_alert_idempotent,
    _merkle_has_global_sequence_unique,
    _table_names,
    parse_incident_alert_ids,
)
from sentinel.models.incident import IncidentAlert
from sentinel.models.outbox import MigrationCheckpoint
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
    scan_unprotected_camera_uris,
)

logger = logging.getLogger("sentinel.migrations.postconditions")

_REQUIRED_MERKLE_TRIGGERS = frozenset(
    {
        "merkle_audit_blocks_no_update",
        "merkle_audit_blocks_no_delete",
    }
)
_REQUIRED_OUTBOX_TABLES = frozenset(
    {
        "footage_change_requests",
        "outbox_jobs",
        "cleanup_outbox_items",
        "migration_checkpoints",
    }
)
_ENCRYPTED_EMBEDDING_PREFIXES = (b"v1:", b"v2:")


@dataclass(frozen=True)
class PostconditionCheck:
    """Single migration postcondition verification outcome."""

    name: str
    ok: bool
    unresolved_count: int
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "unresolved_count": self.unresolved_count,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class MigrationPostconditionsReport:
    """Aggregate report across all post-migration invariant checks."""

    ok: bool
    checks: list[PostconditionCheck]
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checked_at": self.checked_at,
            "failed_checks": [check.name for check in self.checks if not check.ok],
            "total_unresolved": sum(check.unresolved_count for check in self.checks),
            "checks": [check.to_dict() for check in self.checks],
        }


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _scan_incident_backfill_gaps(
    conn: AsyncConnection,
    *,
    batch_size: int = MIGRATION_006_BATCH_SIZE,
) -> dict[str, Any]:
    """Read-only batched scan of ``incidents.alert_ids`` vs ``incident_alerts``."""
    tables = await _table_names(conn)
    has_incidents = "incidents" in tables
    has_incident_alerts = "incident_alerts" in tables
    has_alerts = "alerts" in tables

    if not has_incidents:
        return {
            "has_incidents": False,
            "has_incident_alerts": has_incident_alerts,
            "total_incidents": 0,
            "missing_links": [],
            "missing_links_count": 0,
            "missing_incident_ids": [],
            "malformed_incident_ids": [],
            "malformed_errors": {},
            "cross_tenant_skipped": 0,
        }

    total_incidents = int(
        (await conn.execute(text("SELECT COUNT(*) FROM incidents"))).scalar_one() or 0
    )

    if not has_incident_alerts:
        return {
            "has_incidents": True,
            "has_incident_alerts": False,
            "total_incidents": total_incidents,
            "missing_links": [],
            "missing_links_count": total_incidents,
            "missing_incident_ids": [],
            "malformed_incident_ids": [],
            "malformed_errors": {},
            "cross_tenant_skipped": 0,
        }

    alert_lookup_stmt = text(
        "SELECT id, tenant_id FROM alerts WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    existing_links_stmt = text(
        "SELECT alert_id FROM incident_alerts WHERE incident_id = :incident_id"
    )

    cursor_id = 0
    missing_links: list[tuple[int, int]] = []
    missing_incident_ids: list[int] = []
    malformed_incident_ids: list[int] = []
    malformed_errors: dict[str, str] = {}
    cross_tenant_skipped = 0

    while True:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, tenant_id, alert_ids FROM incidents "
                    "WHERE id > :cursor ORDER BY id LIMIT :limit"
                ),
                {"cursor": cursor_id, "limit": batch_size},
            )
        ).fetchall()
        if not rows:
            break

        for row in rows:
            incident_id = int(row[0])
            incident_tenant_id = row[1]
            raw_alert_ids = row[2]
            cursor_id = incident_id

            alert_ids, parse_error = parse_incident_alert_ids(raw_alert_ids)
            if parse_error is not None:
                malformed_incident_ids.append(incident_id)
                if len(malformed_errors) < MIGRATION_006_MAX_TRACKED_ERRORS:
                    malformed_errors[str(incident_id)] = parse_error
                continue

            if not alert_ids or not has_alerts:
                continue

            alert_rows = (
                await conn.execute(alert_lookup_stmt, {"ids": alert_ids})
            ).fetchall()
            alert_tenants = {int(aid): a_tenant for aid, a_tenant in alert_rows}

            expected_same_tenant: list[int] = []
            for alert_id in alert_ids:
                if alert_id not in alert_tenants:
                    continue
                if alert_tenants[alert_id] != incident_tenant_id:
                    cross_tenant_skipped += 1
                    continue
                expected_same_tenant.append(alert_id)

            if not expected_same_tenant:
                continue

            existing_alert_ids = {
                int(r[0])
                for r in (
                    await conn.execute(
                        existing_links_stmt, {"incident_id": incident_id}
                    )
                ).fetchall()
            }
            incident_missing = [
                aid for aid in expected_same_tenant if aid not in existing_alert_ids
            ]
            if incident_missing:
                missing_incident_ids.append(incident_id)
                for aid in incident_missing:
                    missing_links.append((incident_id, aid))

    return {
        "has_incidents": True,
        "has_incident_alerts": True,
        "total_incidents": total_incidents,
        "missing_links": missing_links,
        "missing_links_count": len(missing_links),
        "missing_incident_ids": missing_incident_ids,
        "malformed_incident_ids": malformed_incident_ids,
        "malformed_errors": malformed_errors,
        "cross_tenant_skipped": cross_tenant_skipped,
    }


async def _check_migration_006(conn: AsyncConnection) -> PostconditionCheck:
    tables = await _table_names(conn)
    checkpoint_status: str | None = None
    checkpoint_cursor: int | None = None
    checkpoint_failed_rows = 0
    checkpoint_last_error: str | None = None
    checkpoint_incomplete = False

    if "migration_checkpoints" in tables:
        cp_row = (
            await conn.execute(
                text(
                    "SELECT status, cursor_id, failed_rows, last_error "
                    "FROM migration_checkpoints "
                    "WHERE migration_version = '006' AND task_name = :task"
                ),
                {"task": MIGRATION_006_TASK_NAME},
            )
        ).first()
        if cp_row is not None:
            checkpoint_status = str(cp_row[0])
            checkpoint_cursor = int(cp_row[1] or 0)
            checkpoint_failed_rows = int(cp_row[2] or 0)
            checkpoint_last_error = str(cp_row[3]) if cp_row[3] is not None else None
            if checkpoint_status in {"failed", "in_progress"}:
                checkpoint_incomplete = True

    scan = await _scan_incident_backfill_gaps(conn)
    if scan["has_incidents"] and not scan["has_incident_alerts"]:
        unresolved = max(1, int(scan["total_incidents"]))
        return PostconditionCheck(
            name="migration_006_incident_backfill",
            ok=False,
            unresolved_count=unresolved,
            message="incident_alerts table is missing while incidents table exists",
            details={
                "checkpoint_status": checkpoint_status,
                "has_incident_alerts": False,
                "total_incidents": scan["total_incidents"],
            },
        )

    missing_links_count = int(scan["missing_links_count"])
    malformed_ids: list[int] = scan["malformed_incident_ids"]
    malformed_count = len(malformed_ids)

    unresolved_count = missing_links_count + malformed_count
    if checkpoint_incomplete and unresolved_count == 0:
        unresolved_count = 1

    ok = (not checkpoint_incomplete) and missing_links_count == 0 and malformed_count == 0

    reasons: list[str] = []
    if checkpoint_incomplete:
        reasons.append(f"checkpoint status is {checkpoint_status!r}")
    if missing_links_count > 0:
        reasons.append(
            f"{missing_links_count} valid incident_alerts link(s) missing across "
            f"{len(scan['missing_incident_ids'])} incident(s)"
        )
    if malformed_count > 0:
        reasons.append(
            f"{malformed_count} quarantined malformed incidents.alert_ids row(s) require repair"
        )

    message = (
        "Migration 006 incident_alerts backfill is complete with zero unresolved rows"
        if ok
        else "; ".join(reasons)
    )

    return PostconditionCheck(
        name="migration_006_incident_backfill",
        ok=ok,
        unresolved_count=unresolved_count,
        message=message,
        details={
            "checkpoint_status": checkpoint_status,
            "checkpoint_cursor_id": checkpoint_cursor,
            "checkpoint_failed_rows": checkpoint_failed_rows,
            "checkpoint_last_error": checkpoint_last_error,
            "missing_links_count": missing_links_count,
            "missing_incident_ids": scan["missing_incident_ids"][:100],
            "malformed_count": malformed_count,
            "malformed_incident_ids": malformed_ids[:MIGRATION_006_MAX_TRACKED_MALFORMED],
            "malformed_errors": scan["malformed_errors"],
            "cross_tenant_skipped": scan["cross_tenant_skipped"],
        },
    )


async def _check_migration_007(conn: AsyncConnection) -> PostconditionCheck:
    unprotected = await scan_unprotected_camera_uris(conn)
    count = len(unprotected)
    ok = count == 0
    message = (
        "All RTSP camera URIs are encrypted with source fingerprints"
        if ok
        else f"{count} RTSP camera(s) have unprotected URIs or missing source fingerprints"
    )
    return PostconditionCheck(
        name="migration_007_camera_credentials",
        ok=ok,
        unresolved_count=count,
        message=message,
        details={
            "unprotected_cameras": unprotected[:100],
            "truncated": count > 100,
        },
    )


async def _check_migration_011(conn: AsyncConnection) -> PostconditionCheck:
    tables = await _table_names(conn)
    if "merkle_audit_blocks" not in tables:
        return PostconditionCheck(
            name="migration_011_merkle_integrity",
            ok=False,
            unresolved_count=1,
            message="merkle_audit_blocks table is missing",
            details={"table_present": False},
        )

    dialect_name = conn.dialect.name
    existing_triggers: set[str] = set()
    if dialect_name == "sqlite":
        rows = (
            await conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'trigger' AND tbl_name = 'merkle_audit_blocks'"
                )
            )
        ).fetchall()
        existing_triggers = {str(r[0]) for r in rows}
    elif dialect_name == "postgresql":
        rows = (
            await conn.execute(
                text(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE NOT tgisinternal "
                    "AND tgrelid = 'merkle_audit_blocks'::regclass"
                )
            )
        ).fetchall()
        existing_triggers = {str(r[0]) for r in rows}

    missing_triggers = sorted(_REQUIRED_MERKLE_TRIGGERS - existing_triggers)

    duplicate_groups = int(
        (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM ("
                    "  SELECT tenant_id, sequence_number "
                    "  FROM merkle_audit_blocks "
                    "  GROUP BY tenant_id, sequence_number "
                    "  HAVING COUNT(*) > 1"
                    ") AS dupes"
                )
            )
        ).scalar_one()
        or 0
    )

    has_legacy_global_unique = await _merkle_has_global_sequence_unique(conn)

    unresolved_count = (
        len(missing_triggers)
        + duplicate_groups
        + (1 if has_legacy_global_unique else 0)
    )
    ok = unresolved_count == 0

    reasons: list[str] = []
    if missing_triggers:
        reasons.append(f"missing append-only trigger(s): {', '.join(missing_triggers)}")
    if duplicate_groups > 0:
        reasons.append(
            f"{duplicate_groups} duplicate (tenant_id, sequence_number) group(s) in merkle_audit_blocks"
        )
    if has_legacy_global_unique:
        reasons.append("legacy global UNIQUE(sequence_number) constraint still present")

    message = (
        "Merkle audit chain triggers and per-tenant sequence uniqueness verified"
        if ok
        else "; ".join(reasons)
    )
    return PostconditionCheck(
        name="migration_011_merkle_integrity",
        ok=ok,
        unresolved_count=unresolved_count,
        message=message,
        details={
            "dialect": dialect_name,
            "existing_triggers": sorted(existing_triggers),
            "missing_triggers": missing_triggers,
            "duplicate_sequence_groups": duplicate_groups,
            "has_legacy_global_unique": has_legacy_global_unique,
        },
    )


async def _check_migration_012(conn: AsyncConnection) -> PostconditionCheck:
    tables = await _table_names(conn)
    legacy_known_faces_count = 0
    unencrypted_samples_count = 0
    missing_samples_table = "known_face_samples" not in tables
    has_legacy_sample_embedding_col = False

    if "known_faces" in tables:
        kf_cols = await _column_names(conn, "known_faces")
        if "embedding" in kf_cols:
            legacy_known_faces_count = int(
                (
                    await conn.execute(
                        text(
                            "SELECT COUNT(*) FROM known_faces "
                            "WHERE embedding IS NOT NULL AND length(embedding) > 0"
                        )
                    )
                ).scalar_one()
                or 0
            )

    if not missing_samples_table:
        sample_cols = await _column_names(conn, "known_face_samples")
        if "embedding" in sample_cols:
            has_legacy_sample_embedding_col = True
            unencrypted_samples_count += int(
                (
                    await conn.execute(
                        text(
                            "SELECT COUNT(*) FROM known_face_samples "
                            "WHERE embedding IS NOT NULL AND length(embedding) > 0"
                        )
                    )
                ).scalar_one()
                or 0
            )

        if "embedding_enc" in sample_cols and "embedding_nonce" in sample_cols:
            unencrypted_samples_count += int(
                (
                    await conn.execute(
                        text(
                            "SELECT COUNT(*) FROM known_face_samples "
                            "WHERE embedding_enc IS NULL OR embedding_nonce IS NULL"
                        )
                    )
                ).scalar_one()
                or 0
            )
        elif "encrypted_embedding" in sample_cols:
            has_status = "status" in sample_cols
            select_sql = (
                "SELECT id, status, encrypted_embedding FROM known_face_samples"
                if has_status
                else "SELECT id, 'ready', encrypted_embedding FROM known_face_samples"
            )
            sample_rows = (await conn.execute(text(select_sql))).fetchall()
            for _sid, status, blob in sample_rows:
                if blob is None or len(blob) == 0:
                    if str(status or "").lower() == "ready":
                        unencrypted_samples_count += 1
                    continue
                raw_bytes = bytes(blob)
                if not any(
                    raw_bytes.startswith(prefix)
                    for prefix in _ENCRYPTED_EMBEDDING_PREFIXES
                ):
                    unencrypted_samples_count += 1

    unresolved_count = (
        legacy_known_faces_count
        + unencrypted_samples_count
        + (1 if missing_samples_table else 0)
        + (1 if has_legacy_sample_embedding_col else 0)
    )
    ok = unresolved_count == 0

    reasons: list[str] = []
    if missing_samples_table:
        reasons.append("known_face_samples table is missing")
    if legacy_known_faces_count > 0:
        reasons.append(
            f"{legacy_known_faces_count} known_faces row(s) still contain legacy plaintext embeddings"
        )
    if has_legacy_sample_embedding_col:
        reasons.append("legacy plaintext 'embedding' column still exists on known_face_samples")
    if unencrypted_samples_count > 0:
        reasons.append(
            f"{unencrypted_samples_count} known_face_samples row(s) lack valid encrypted embeddings"
        )

    message = (
        "All biometric face tables use encrypted embeddings with zero legacy plaintext rows"
        if ok
        else "; ".join(reasons)
    )
    return PostconditionCheck(
        name="migration_012_face_encryption",
        ok=ok,
        unresolved_count=unresolved_count,
        message=message,
        details={
            "known_face_samples_present": not missing_samples_table,
            "legacy_plaintext_known_faces": legacy_known_faces_count,
            "has_legacy_sample_embedding_column": has_legacy_sample_embedding_col,
            "unencrypted_samples_count": unencrypted_samples_count,
        },
    )


async def _check_migration_017_24_schema(conn: AsyncConnection) -> PostconditionCheck:
    tables = await _table_names(conn)
    missing_tables = sorted(_REQUIRED_OUTBOX_TABLES - tables)
    column_issues: list[str] = []
    column_lengths: dict[str, int | None] = {}

    if "footage_change_requests" in tables:
        fcr_cols = await _column_names(conn, "footage_change_requests")
        if "status" not in fcr_cols:
            column_issues.append("footage_change_requests.status column is missing")
        else:
            status_len = await _column_length(conn, "footage_change_requests", "status")
            column_lengths["footage_change_requests.status"] = status_len
            if status_len is not None and status_len < 40:
                column_issues.append(
                    f"footage_change_requests.status width is {status_len} (< 40)"
                )

    if "ratchet_epoch_pubkeys" in tables:
        pk_cols = await _column_names(conn, "ratchet_epoch_pubkeys")
        if "public_key_b64" in pk_cols:
            pk_len = await _column_length(conn, "ratchet_epoch_pubkeys", "public_key_b64")
            column_lengths["ratchet_epoch_pubkeys.public_key_b64"] = pk_len
            if pk_len is not None and pk_len < 4096:
                column_issues.append(
                    f"ratchet_epoch_pubkeys.public_key_b64 width is {pk_len} (expected TEXT)"
                )

    if "merkle_epoch_seals" in tables:
        seal_cols = await _column_names(conn, "merkle_epoch_seals")
        if "signature_base64" in seal_cols:
            sig_len = await _column_length(conn, "merkle_epoch_seals", "signature_base64")
            column_lengths["merkle_epoch_seals.signature_base64"] = sig_len
            if sig_len is not None and sig_len < 4096:
                column_issues.append(
                    f"merkle_epoch_seals.signature_base64 width is {sig_len} (expected TEXT)"
                )

    unresolved_count = len(missing_tables) + len(column_issues)
    ok = unresolved_count == 0

    reasons: list[str] = []
    if missing_tables:
        reasons.append(f"missing required table(s): {', '.join(missing_tables)}")
    reasons.extend(column_issues)

    message = (
        "Migrations 017-024 widened columns and outbox/checkpoint tables verified"
        if ok
        else "; ".join(reasons)
    )
    return PostconditionCheck(
        name="migration_017_24_schema_columns",
        ok=ok,
        unresolved_count=unresolved_count,
        message=message,
        details={
            "missing_tables": missing_tables,
            "column_issues": column_issues,
            "column_lengths": column_lengths,
        },
    )


async def _run_all_checks(conn: AsyncConnection) -> MigrationPostconditionsReport:
    checks = [
        await _check_migration_006(conn),
        await _check_migration_007(conn),
        await _check_migration_011(conn),
        await _check_migration_012(conn),
        await _check_migration_017_24_schema(conn),
    ]
    return MigrationPostconditionsReport(
        ok=all(check.ok for check in checks),
        checks=checks,
        checked_at=_utcnow_iso(),
    )


async def verify_migration_postconditions(
    engine_or_conn: AsyncEngine | AsyncConnection | AsyncSession,
) -> MigrationPostconditionsReport:
    """Verify post-migration data & schema invariants without mutating the database."""
    if isinstance(engine_or_conn, AsyncConnection):
        return await _run_all_checks(engine_or_conn)
    if isinstance(engine_or_conn, AsyncSession):
        conn = await engine_or_conn.connection()
        return await _run_all_checks(conn)
    if isinstance(engine_or_conn, AsyncEngine) or (
        hasattr(engine_or_conn, "connect") and callable(engine_or_conn.connect)
    ):
        async with engine_or_conn.connect() as conn:
            return await _run_all_checks(conn)
    raise TypeError(
        "verify_migration_postconditions expects an AsyncEngine, AsyncConnection, or AsyncSession"
    )


async def _upsert_checkpoint_state(
    conn: AsyncConnection,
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
    now_ts = _checkpoint_timestamp(conn.dialect.name)
    existing = (
        await conn.execute(
            text(
                "SELECT id FROM migration_checkpoints "
                "WHERE migration_version = :version AND task_name = :task"
            ),
            {"version": migration_version, "task": task_name},
        )
    ).first()
    if existing is None:
        await conn.execute(
            text(
                "INSERT INTO migration_checkpoints "
                "(migration_version, task_name, status, cursor_id, total_rows, "
                "processed_rows, failed_rows, details_json, last_error, updated_at) "
                "VALUES (:version, :task, :status, :cursor_id, :total_rows, "
                ":processed_rows, :failed_rows, :details_json, :last_error, :updated_at)"
            ),
            {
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
            },
        )
    else:
        await conn.execute(
            text(
                "UPDATE migration_checkpoints "
                "SET status = :status, cursor_id = :cursor_id, total_rows = :total_rows, "
                "processed_rows = :processed_rows, failed_rows = :failed_rows, "
                "details_json = :details_json, last_error = :last_error, updated_at = :updated_at "
                "WHERE migration_version = :version AND task_name = :task"
            ),
            {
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
            },
        )


async def repair_migration_backfills(
    engine: AsyncEngine,
    *,
    dry_run: bool = False,
    batch_size: int = MIGRATION_006_BATCH_SIZE,
) -> dict[str, Any]:
    """Safely inspect or repair missing Migration 006 links and unprotected 007 RTSP URIs.

    When ``dry_run=True``, performs strictly read-only inspection and reports exact
    ``would_repair`` counts without mutating the database.
    """
    async with engine.connect() as conn:
        scan_006 = await _scan_incident_backfill_gaps(conn, batch_size=batch_size)
        unprotected_007 = await scan_unprotected_camera_uris(conn)

    would_repair_006 = len(scan_006["missing_links"])
    would_repair_007 = len(unprotected_007)
    total_would_repair = would_repair_006 + would_repair_007

    if dry_run:
        return {
            "dry_run": True,
            "checked_at": _utcnow_iso(),
            "would_repair": total_would_repair,
            "repaired": 0,
            "migration_006": {
                "would_repair": would_repair_006,
                "repaired": 0,
                "missing_incident_ids": scan_006["missing_incident_ids"][:100],
                "malformed_incident_ids": scan_006["malformed_incident_ids"][
                    :MIGRATION_006_MAX_TRACKED_MALFORMED
                ],
                "cross_tenant_skipped": scan_006["cross_tenant_skipped"],
            },
            "migration_007": {
                "would_repair": would_repair_007,
                "repaired": 0,
                "failed_camera_ids": [],
                "unprotected_cameras": unprotected_007[:100],
            },
            "postconditions_after": None,
        }

    # ── Repair 006: batched idempotent insert of missing same-tenant links ──
    repaired_006 = 0
    if scan_006["has_incidents"]:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync: IncidentAlert.__table__.create(sync, checkfirst=True)
            )
            await conn.run_sync(
                lambda sync: MigrationCheckpoint.__table__.create(sync, checkfirst=True)
            )

        # If incident_alerts didn't exist before we created it, rescan links now
        if not scan_006["has_incident_alerts"]:
            async with engine.connect() as conn:
                scan_006 = await _scan_incident_backfill_gaps(conn, batch_size=batch_size)
            would_repair_006 = len(scan_006["missing_links"])

        missing_links: list[tuple[int, int]] = scan_006["missing_links"]
        for offset in range(0, len(missing_links), batch_size):
            chunk = missing_links[offset : offset + batch_size]
            async with engine.begin() as conn:
                for incident_id, alert_id in chunk:
                    if await _insert_incident_alert_idempotent(conn, incident_id, alert_id):
                        repaired_006 += 1

        max_incident_id = 0
        async with engine.begin() as conn:
            row = (await conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM incidents"))).first()
            if row is not None:
                max_incident_id = int(row[0] or 0)
            malformed_ids = scan_006["malformed_incident_ids"]
            cp_status = "completed_with_unresolved" if malformed_ids else "completed"
            await _upsert_checkpoint_state(
                conn,
                migration_version="006",
                task_name=MIGRATION_006_TASK_NAME,
                status=cp_status,
                cursor_id=max_incident_id,
                total_rows=int(scan_006["total_incidents"]),
                processed_rows=int(scan_006["total_incidents"]),
                failed_rows=len(malformed_ids),
                details={
                    "malformed_incident_ids": malformed_ids[:MIGRATION_006_MAX_TRACKED_MALFORMED],
                    "malformed_truncated": len(malformed_ids) > MIGRATION_006_MAX_TRACKED_MALFORMED,
                    "malformed_errors": scan_006["malformed_errors"],
                    "repaired_links": repaired_006,
                    "cross_tenant_skipped": scan_006["cross_tenant_skipped"],
                },
                last_error=None,
            )

    # ── Repair 007: encrypt unprotected RTSP URIs and backfill fingerprints ──
    repaired_007 = 0
    failed_camera_ids: list[int] = []
    if unprotected_007:
        target_ids = [int(item["camera_id"]) for item in unprotected_007]
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync: MigrationCheckpoint.__table__.create(sync, checkfirst=True)
            )
            cam_cols = await _column_names(conn, "cameras")
            if "source_fingerprint" not in cam_cols:
                await conn.exec_driver_sql(
                    "ALTER TABLE cameras ADD COLUMN source_fingerprint VARCHAR(64)"
                )

            rows = (
                await conn.execute(
                    text(
                        "SELECT id, source_type, source_uri FROM cameras "
                        "WHERE id IN :ids ORDER BY id"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": target_ids},
                )
            ).fetchall()

            for camera_id, source_type, stored_uri in rows:
                try:
                    plain_uri = reveal_camera_uri(stored_uri)
                    protected_uri = protect_camera_uri(plain_uri, source_type)
                    fingerprint = camera_source_fingerprint(plain_uri, source_type)
                except Exception:
                    logger.error(
                        "Repair could not protect credentials for camera %s",
                        camera_id,
                    )
                    failed_camera_ids.append(int(camera_id))
                    continue

                await conn.execute(
                    text(
                        "UPDATE cameras SET source_uri = :source_uri, "
                        "source_fingerprint = :fingerprint WHERE id = :camera_id"
                    ),
                    {
                        "source_uri": protected_uri,
                        "fingerprint": fingerprint,
                        "camera_id": int(camera_id),
                    },
                )
                repaired_007 += 1

            await conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_cameras_source_fingerprint "
                "ON cameras(source_fingerprint)"
            )
            await _upsert_checkpoint_state(
                conn,
                migration_version="007",
                task_name="camera_credentials_repair",
                status="completed_with_unresolved" if failed_camera_ids else "completed",
                cursor_id=max(target_ids) if target_ids else 0,
                total_rows=len(target_ids),
                processed_rows=len(rows),
                failed_rows=len(failed_camera_ids),
                details={
                    "repaired_cameras": repaired_007,
                    "failed_camera_ids": failed_camera_ids[:100],
                },
                last_error=(
                    f"{len(failed_camera_ids)} camera(s) failed credential protection"
                    if failed_camera_ids
                    else None
                ),
            )

    postconditions_after = await verify_migration_postconditions(engine)
    return {
        "dry_run": False,
        "checked_at": _utcnow_iso(),
        "would_repair": would_repair_006 + would_repair_007,
        "repaired": repaired_006 + repaired_007,
        "migration_006": {
            "would_repair": would_repair_006,
            "repaired": repaired_006,
            "missing_incident_ids": scan_006["missing_incident_ids"][:100],
            "malformed_incident_ids": scan_006["malformed_incident_ids"][
                :MIGRATION_006_MAX_TRACKED_MALFORMED
            ],
            "cross_tenant_skipped": scan_006["cross_tenant_skipped"],
        },
        "migration_007": {
            "would_repair": would_repair_007,
            "repaired": repaired_007,
            "failed_camera_ids": failed_camera_ids,
            "unprotected_cameras": unprotected_007[:100],
        },
        "postconditions_after": postconditions_after.to_dict(),
    }


__all__ = [
    "MigrationPostconditionsReport",
    "PostconditionCheck",
    "repair_migration_backfills",
    "verify_migration_postconditions",
]
