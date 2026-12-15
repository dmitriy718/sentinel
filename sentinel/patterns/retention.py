"""Early Warning retention (plan §5 R3, §6 F6, §7 minors). Runs inside the
existing daily tenant retention job (:func:`sentinel.maintenance.enforce_tenant_retention`).

* Shadow and timeline-only events (no Alert) and their clips: deleted at
  ``min(30 days, tenant retention)`` (tenant retention has the 7-day floor).
  Pattern events have no legal-hold mechanism of their own; the existing
  footage protection (:func:`sentinel.footage.protection.protected_evidence_paths`,
  incident-linked or escalated alerts) is honoured for any clip path it covers,
  otherwise there is no exception.
* Events with an Alert follow alert retention: they are deleted with their
  Alert (FK cascade) and their clips are ordinary alert clips.
* Feedback is deleted with its event.
* Feature samples: at most 30 days.
* DPIA documents: deleted with their site/tenant (rows whose site is gone and
  files no row references are removed).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.policy import RETENTION_MIN_DAYS
from sentinel.footage.protection import protected_evidence_paths
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternDpiaDocument,
    PatternEvent,
    PatternEventClip,
    PatternFeedback,
)
from sentinel.patterns.sampling import purge_expired_samples

logger = logging.getLogger("sentinel.patterns.retention")

SHORT_RETENTION_DAYS = 30


def now_ts() -> float:
    import time  # noqa: PLC0415

    return time.time()


def short_retention_days(tenant_retention_days: int | None) -> int:
    effective = max(int(tenant_retention_days or 0), RETENTION_MIN_DAYS)
    return min(SHORT_RETENTION_DAYS, effective)


def _unlink(path: str) -> bool:
    try:
        candidate = Path(path)
        if candidate.is_file() and not candidate.is_symlink():
            candidate.chmod(0o640)
            candidate.unlink()
            return True
    except OSError:
        logger.warning("Could not delete pattern media %s", Path(path).name)
    return False


async def apply_pattern_retention(
    session: AsyncSession,
    tenant_id: int,
    tenant_retention_days: int | None,
    *,
    now: datetime | None = None,
    dpia_root: Path | None = None,
) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    days = short_retention_days(tenant_retention_days)
    cutoff = (now - timedelta(days=days)).replace(tzinfo=None)
    protected = await protected_evidence_paths(session, tenant_id)
    events = (
        await session.execute(
            select(PatternEvent.id).where(
                PatternEvent.tenant_id == tenant_id,
                PatternEvent.alert_id.is_(None),
                PatternEvent.created_at < cutoff,
            )
        )
    ).scalars().all()
    removed = {"events": 0, "clips": 0, "files": 0, "feedback": 0, "samples": 0, "dpia": 0, "held": 0}
    if events:
        clips = (
            await session.execute(select(PatternEventClip).where(PatternEventClip.event_id.in_(events)))
        ).scalars().all()
        held_events = {c.event_id for c in clips if c.path in protected}
        removed["held"] = len(held_events)
        doomed = [e for e in events if e not in held_events]
        for clip in clips:
            if clip.event_id in held_events:
                continue
            if _unlink(clip.path):
                removed["files"] += 1
            removed["clips"] += 1
        if doomed:
            await session.execute(delete(PatternEventClip).where(PatternEventClip.event_id.in_(doomed)))
            result = await session.execute(delete(PatternFeedback).where(PatternFeedback.event_id.in_(doomed)))
            removed["feedback"] = int(result.rowcount or 0)
            result = await session.execute(delete(PatternEvent).where(PatternEvent.id.in_(doomed)))
            removed["events"] = int(result.rowcount or 0)
    removed["samples"] = await purge_expired_samples(session, tenant_id, now=now)
    removed["dpia"] = await purge_orphan_dpia(session, tenant_id, dpia_root=dpia_root)
    await session.commit()
    if any(v for k, v in removed.items() if k != "held"):
        logger.info("Early Warning retention for tenant %s: %s", tenant_id, removed)
    return removed


async def purge_orphan_dpia(session: AsyncSession, tenant_id: int, *, dpia_root: Path | None = None) -> int:
    """Delete DPIA rows whose site no longer exists, and unreferenced files."""
    site_ids = select(Site.id).where(Site.tenant_id == tenant_id)
    orphans = (
        await session.execute(
            select(PatternDpiaDocument).where(
                PatternDpiaDocument.tenant_id == tenant_id, PatternDpiaDocument.site_id.not_in(site_ids)
            )
        )
    ).scalars().all()
    count = 0
    for doc in orphans:
        _unlink(doc.path)
        await session.delete(doc)
        count += 1
    if dpia_root is not None:
        tenant_dir = Path(dpia_root) / str(tenant_id)
        if tenant_dir.is_dir():
            referenced = {
                str(Path(p).resolve())
                for p in (
                    await session.execute(
                        select(PatternDpiaDocument.path).where(PatternDpiaDocument.tenant_id == tenant_id)
                    )
                ).scalars()
            }
            grace = now_ts() - 3600  # never race an upload that has not committed yet
            for file in tenant_dir.iterdir():
                if (
                    file.is_file()
                    and str(file.resolve()) not in referenced
                    and file.stat().st_mtime < grace
                    and _unlink(str(file))
                ):
                    count += 1
    await session.flush()
    return count
