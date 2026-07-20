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
    """Insert an audit row in the caller's transaction.

    Security-sensitive state and its audit record succeed or fail together.
    Callers retain responsibility for committing or rolling back.
    """
    entry = AuditLog(
        tenant_id=tenant_id,
        user_id=user_id,
        action=action[:100],
        resource_type=resource_type[:50],
        resource_id=(
            str(resource_id)[:100] if resource_id is not None else None
        ),
        details=details,
        ip_address=ip_address[:45] if ip_address else None,
        timestamp=datetime.now(timezone.utc),
    )
    session.add(entry)
    await session.flush()
