"""Protection and stable matching for camera connection strings."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from sqlalchemy import inspect, text

from sentinel.utils.network import redact_url_credentials
from sentinel.utils.security import (
    decrypt_with_device_keys,
    encrypt_value,
    get_device_key,
)

_PREFIX = "enc:v1:"
_FALLBACK_CRED_RE = re.compile(r"(://[^/\s:@]+):([^/\s@]+)@")


def protect_camera_uri(uri: str, source_type: str) -> str:
    """Encrypt network camera URIs; local device identifiers are not secrets."""
    if source_type != "rtsp" or uri.startswith(_PREFIX):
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
    """Return True for non-RTSP sources or RTSP URIs encrypted with ``enc:v1:``."""
    if (source_type or "").strip().lower() != "rtsp":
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


def scan_unprotected_camera_uris_sync(connection) -> list[dict[str, Any]]:
    """Synchronously scan ``cameras`` for unprotected RTSP URIs or missing fingerprints.

    Usable directly inside ``await conn.run_sync(scan_unprotected_camera_uris_sync)``.
    Any embedded credentials in returned diagnostics are always redacted.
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
        if (source_type or "").strip().lower() != "rtsp":
            continue
        uri_protected = is_camera_uri_protected(source_uri, source_type)
        has_fingerprint = bool(fingerprint)
        if uri_protected and has_fingerprint:
            continue
        reasons: list[str] = []
        if not uri_protected:
            reasons.append("unencrypted_rtsp_uri")
        if not has_fingerprint:
            reasons.append("missing_source_fingerprint")
        findings.append(
            {
                "camera_id": int(camera_id),
                "tenant_id": int(tenant_id) if tenant_id is not None else None,
                "name": str(name) if name is not None else None,
                "source_type": str(source_type),
                "uri_protected": uri_protected,
                "has_fingerprint": has_fingerprint,
                "redacted_uri": _redact_diagnostic_uri(source_uri),
                "reasons": reasons,
            }
        )
    return findings


async def scan_unprotected_camera_uris(connection_or_session) -> list[dict[str, Any]]:
    """Scan ``cameras`` for RTSP rows lacking ``enc:v1:`` protection or ``source_fingerprint``.

    Accepts an ``AsyncEngine``, ``AsyncConnection``, or ``AsyncSession``.
    Returned diagnostics strictly redact any embedded URI credentials.
    """
    if hasattr(connection_or_session, "run_sync"):
        return await connection_or_session.run_sync(scan_unprotected_camera_uris_sync)
    if hasattr(connection_or_session, "connection") and callable(
        connection_or_session.connection
    ):
        conn = await connection_or_session.connection()
        return await conn.run_sync(scan_unprotected_camera_uris_sync)
    if hasattr(connection_or_session, "connect") and callable(
        connection_or_session.connect
    ):
        async with connection_or_session.connect() as conn:
            return await conn.run_sync(scan_unprotected_camera_uris_sync)
    raise TypeError(
        "scan_unprotected_camera_uris expects an AsyncEngine, AsyncConnection, or AsyncSession"
    )
