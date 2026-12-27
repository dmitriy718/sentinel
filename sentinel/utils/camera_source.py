"""Protection and stable matching for camera connection strings."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from sentinel.utils.network import redact_url_credentials
from sentinel.utils.security import (
    decrypt_with_device_keys,
    encrypt_value,
    get_device_key,
)

_PREFIX = "enc:v1:"
_FALLBACK_CRED_RE = re.compile(r"(://[^/\s:@?#]+):([^/\s?#]+)@")


def protect_camera_uri(uri: str, source_type: str) -> str:
    """Encrypt network camera URIs; local device identifiers are not secrets."""
    normalized_type = (source_type or "").strip().lower()
    if normalized_type not in {"rtsp", "rtsps"} or uri.startswith(_PREFIX):
        return uri
    return _PREFIX + encrypt_value(uri, get_device_key())


def reveal_camera_uri(value: str) -> str:
    """Return a plaintext camera URI, supporting legacy unencrypted rows and key rotation."""
    if not value.startswith(_PREFIX):
        return value
    return decrypt_with_device_keys(value.removeprefix(_PREFIX))


def camera_source_fingerprint(uri: str, source_type: str) -> str:
    """Installation-local keyed fingerprint for duplicate detection."""
    canonical = f"{source_type}\0{uri}".encode("utf-8")
    return hmac.new(get_device_key(), canonical, hashlib.sha256).hexdigest()


def is_camera_uri_protected(value: str | None, source_type: str | None) -> bool:
    """Return True for non-RTSP sources or RTSP/RTSPS URIs encrypted with ``enc:v1:``."""
    if (source_type or "").strip().lower() not in {"rtsp", "rtsps"}:
        return True
    return isinstance(value, str) and value.startswith(_PREFIX)


def _redact_diagnostic_uri(value: str | None) -> str:
    if not isinstance(value, str) or not value:
        return ""
    if value.startswith(_PREFIX):
        return f"{_PREFIX}<redacted>"
    try:
        redacted = redact_url_credentials(value)
    except Exception:
        redacted = value
    return _FALLBACK_CRED_RE.sub(r"\1:***@", redacted)


def redact_camera_uri(value: str | None) -> str:
    """Return a log-safe camera URI with any embedded credentials redacted."""
    return _redact_diagnostic_uri(value)


def redact_credentials_in_text(text_value: str) -> str:
    """Redact any embedded ``scheme://user:pass@`` credentials from diagnostic strings."""
    return _FALLBACK_CRED_RE.sub(r"\1:***@", text_value)


_UNRESOLVED_CHECKPOINT_STATUSES = frozenset(
    {"failed", "unresolved", "in_progress", "completed_with_unresolved"}
)
_CREDENTIAL_MIGRATION_VERSIONS = ("007", "027")


def scan_unprotected_camera_uris_sync(
    connection,
    *,
    verify_decryptable: bool = False,
) -> list[dict[str, Any]]:
    """Synchronously scan ``cameras`` for unprotected RTSP URIs or missing fingerprints.

    Usable directly inside ``await conn.run_sync(scan_unprotected_camera_uris_sync)``.
    When ``verify_decryptable=True``, encrypted ``enc:v1:`` RTSP URIs are also
    checked for decryptability with the active device key ring without crashing
    on corrupt rows. Any embedded credentials in returned diagnostics are always
    redacted.
    """
    inspector = inspect(connection)
    if "cameras" not in set(inspector.get_table_names()):
        return []

    columns = {col["name"] for col in inspector.get_columns("cameras")}
    if "source_type" not in columns or "source_uri" not in columns:
        return []

    has_fp_col = "source_fingerprint" in columns
    has_tenant_col = "tenant_id" in columns
    has_name_col = "name" in columns

    select_parts = [
        "id",
        "tenant_id" if has_tenant_col else "NULL AS tenant_id",
        "name" if has_name_col else "NULL AS name",
        "source_type",
        "source_uri",
        "source_fingerprint" if has_fp_col else "NULL AS source_fingerprint",
    ]
    rows = connection.execute(
        text(f"SELECT {', '.join(select_parts)} FROM cameras ORDER BY id")
    ).fetchall()

    findings: list[dict[str, Any]] = []
    for row in rows:
        camera_id, tenant_id, name, source_type, source_uri, fingerprint = row
        if (source_type or "").strip().lower() not in {"rtsp", "rtsps"}:
            continue
        uri_protected = is_camera_uri_protected(source_uri, source_type)
        has_fingerprint = bool(fingerprint)
        decryptable: bool | None = None
        if verify_decryptable and uri_protected:
            try:
                reveal_camera_uri(str(source_uri))
                decryptable = True
            except Exception:
                decryptable = False

        if uri_protected and has_fingerprint and decryptable is not False:
            continue
        reasons: list[str] = []
        if not uri_protected:
            reasons.append("unencrypted_rtsp_uri")
        if not has_fingerprint:
            reasons.append("missing_source_fingerprint")
        if decryptable is False:
            reasons.append("undecryptable_rtsp_uri")
        entry: dict[str, Any] = {
            "camera_id": int(camera_id),
            "tenant_id": int(tenant_id) if tenant_id is not None else None,
            "name": str(name) if name is not None else None,
            "source_type": str(source_type),
            "uri_protected": uri_protected,
            "has_fingerprint": has_fingerprint,
            "redacted_uri": _redact_diagnostic_uri(source_uri),
            "reasons": reasons,
        }
        if verify_decryptable:
            entry["decryptable"] = decryptable
        findings.append(entry)
    return findings


def list_unresolved_credential_checkpoints_sync(connection) -> list[dict[str, Any]]:
    """Return any unresolved ``007``/``027`` camera credential rows in ``migration_checkpoints``."""
    inspector = inspect(connection)
    if "migration_checkpoints" not in set(inspector.get_table_names()):
        return []

    rows = connection.execute(
        text(
            "SELECT migration_version, task_name, status, failed_rows, last_error, details_json "
            "FROM migration_checkpoints "
            "WHERE migration_version IN ('007', '027') "
            "ORDER BY migration_version, task_name"
        )
    ).fetchall()

    unresolved: list[dict[str, Any]] = []
    for version, task_name, status, failed_rows, last_error, _details_json in rows:
        status_str = str(status or "")
        failed_count = int(failed_rows or 0)
        if status_str in _UNRESOLVED_CHECKPOINT_STATUSES or (
            status_str != "completed" and failed_count > 0
        ):
            unresolved.append(
                {
                    "migration_version": str(version),
                    "task_name": str(task_name),
                    "status": status_str,
                    "failed_rows": failed_count,
                    "last_error": redact_credentials_in_text(str(last_error))
                    if last_error
                    else None,
                }
            )
    return unresolved


async def scan_unprotected_camera_uris(
    connection_or_session,
    *,
    verify_decryptable: bool = False,
) -> list[dict[str, Any]]:
    """Scan ``cameras`` for RTSP rows lacking ``enc:v1:`` protection or ``source_fingerprint``.

    Accepts an ``AsyncEngine``, ``AsyncConnection``, or ``AsyncSession``.
    Returned diagnostics strictly redact any embedded URI credentials.
    """
    def _scan(sync_conn):
        return scan_unprotected_camera_uris_sync(
            sync_conn, verify_decryptable=verify_decryptable
        )

    if isinstance(connection_or_session, AsyncConnection):
        return await connection_or_session.run_sync(_scan)
    if isinstance(connection_or_session, AsyncSession):
        conn = await connection_or_session.connection()
        return await conn.run_sync(_scan)
    if isinstance(connection_or_session, AsyncEngine) or (
        hasattr(connection_or_session, "connect") and callable(connection_or_session.connect)
    ):
        async with connection_or_session.connect() as conn:
            return await conn.run_sync(_scan)
    if hasattr(connection_or_session, "run_sync"):
        return await connection_or_session.run_sync(_scan)
    raise TypeError(
        "scan_unprotected_camera_uris expects an AsyncEngine, AsyncConnection, or AsyncSession"
    )


async def inspect_camera_credential_protection(
    connection_or_session,
    *,
    verify_decryptable: bool = False,
) -> dict[str, Any]:
    """Return overall camera credential protection readiness across rows and checkpoints."""

    def _inspect(sync_conn) -> dict[str, Any]:
        unprotected = scan_unprotected_camera_uris_sync(
            sync_conn, verify_decryptable=verify_decryptable
        )
        unresolved_checkpoints = list_unresolved_credential_checkpoints_sync(sync_conn)
        is_ready = len(unprotected) == 0 and len(unresolved_checkpoints) == 0
        return {
            "ready": is_ready,
            "status": "verified" if is_ready else "unresolved",
            "unresolved_camera_count": len(unprotected),
            "unresolved_checkpoints": unresolved_checkpoints,
            "unprotected_cameras": unprotected,
        }

    if isinstance(connection_or_session, AsyncConnection):
        return await connection_or_session.run_sync(_inspect)
    if isinstance(connection_or_session, AsyncSession):
        conn = await connection_or_session.connection()
        return await conn.run_sync(_inspect)
    if isinstance(connection_or_session, AsyncEngine) or (
        hasattr(connection_or_session, "connect") and callable(connection_or_session.connect)
    ):
        async with connection_or_session.connect() as conn:
            return await conn.run_sync(_inspect)
    if hasattr(connection_or_session, "run_sync"):
        return await connection_or_session.run_sync(_inspect)
    raise TypeError(
        "inspect_camera_credential_protection expects an AsyncEngine, AsyncConnection, or AsyncSession"
    )
