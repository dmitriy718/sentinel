"""Identity isolation for Early Warning clips (plan §5 R3, §6 F6).

Clips of ``pattern:*`` alerts (and shadow/timeline-only pattern clips) must
never reach face search, ReID ingest or natural-language search embedding.
Every such entry point calls :func:`ensure_not_pattern_alert` (403) or
:func:`is_pattern_media` before touching the media.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.alert import Alert, AlertClip
from sentinel.models.pattern import PatternEventClip
from sentinel.patterns.catalog import is_pattern_alert_type

EXCLUDED_DETAIL = "Early Warning clips are excluded from face search, re-identification and search indexing"


async def is_pattern_alert(session: AsyncSession, tenant_id: int, alert_id: int) -> bool:
    alert_type = (
        await session.execute(select(Alert.alert_type).where(Alert.id == alert_id, Alert.tenant_id == tenant_id))
    ).scalar_one_or_none()
    return is_pattern_alert_type(alert_type)


async def ensure_not_pattern_alert(session: AsyncSession, tenant_id: int, alert_id: int) -> None:
    """403 for face search / ReID / NL indexing of a ``pattern:*`` alert's clips."""
    if await is_pattern_alert(session, tenant_id, alert_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=EXCLUDED_DETAIL)


async def is_pattern_media(session: AsyncSession, tenant_id: int, path: str) -> bool:
    """True if a clip/thumbnail path belongs to a pattern alert or a pattern event clip."""
    hit = (
        await session.execute(
            select(Alert.alert_type)
            .join(AlertClip, AlertClip.alert_id == Alert.id)
            .where(Alert.tenant_id == tenant_id, (AlertClip.file_path == path) | (AlertClip.thumbnail_path == path))
        )
    ).scalars().all()
    if any(is_pattern_alert_type(t) for t in hit):
        return True
    return (
        await session.execute(
            select(PatternEventClip.id).where(PatternEventClip.tenant_id == tenant_id, PatternEventClip.path == path)
        )
    ).first() is not None
