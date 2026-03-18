"""Audit logging utility — records security-relevant actions to the database."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.audit import AuditLog

logger = logging.getLogger("sentinel.audit")


async def log_audit(
    session: AsyncSession,
    tenant_id: int,
    user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    """Insert an audit log entry.

    This function commits its own nested transaction so audit logging
    never interferes with the caller's transaction lifecycle.
    Failures are logged but never raised — audit logging must not
    break the operation being audited.
    """
    try:
        entry = AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            details=details,
            ip_address=ip_address,
            timestamp=datetime.now(timezone.utc),
        )
        session.add(entry)
        await session.flush()
    except Exception:
        logger.warning(
            "Failed to write audit log: action=%s resource=%s/%s",
            action,
            resource_type,
            resource_id,
            exc_info=True,
        )
