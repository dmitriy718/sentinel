"""Evidence that automatic and approved deletions must never remove."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.alert import Alert, AlertClip
from sentinel.models.incident import IncidentAlert


async def protected_evidence_paths(session: AsyncSession, tenant_id: int) -> set[str]:
    """Clip and thumbnail paths for incident-linked or ever-escalated alerts."""
    incident_alerts = select(IncidentAlert.alert_id)
    result = await session.execute(
        select(AlertClip.file_path, AlertClip.thumbnail_path)
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.tenant_id == tenant_id,
            or_(
                Alert.id.in_(incident_alerts),
                Alert.status == "escalated",
                Alert.evidence_protected_at.isnot(None),
            ),
        )
    )
    return {value for row in result for value in row if value}
