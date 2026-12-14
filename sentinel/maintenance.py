"""Low-overhead maintenance tasks shared by the durable edge worker."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.config import SentinelConfig
from sentinel.footage.executor import run_due_footage_changes
from sentinel.footage.policy import RETENTION_MIN_DAYS
from sentinel.footage.protection import protected_evidence_paths
from sentinel.models.base import get_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.heatmap import HeatmapData
from sentinel.models.tenant import Tenant
from sentinel.services.heatmap import (
    GRID_COLS,
    GRID_ROWS,
    REDIS_KEY_PREFIX,
    flush_to_grid,
)
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.services.scheduler import check_schedules
from sentinel.watchdog.recovery import cleanup_old_clips

logger = logging.getLogger("sentinel.maintenance")


@dataclass
class MaintenanceState:
    schedules_at: float = 0.0
    heatmaps_at: float = 0.0
    retention_at: float = 0.0
    footage_changes_at: float = 0.0


def _restore_heatmap(
    client: redis.Redis,
    tenant_id: int,
    camera_id: int,
    grid: list[list[int]],
) -> None:
    key = f"{REDIS_KEY_PREFIX}:{tenant_id}:{camera_id}"
    with client.pipeline(transaction=False) as pipeline:
        for row, values in enumerate(grid):
            for column, count in enumerate(values):
                if count:
                    pipeline.hincrby(key, f"{row}:{column}", count)
        pipeline.expire(key, 86400)
        pipeline.execute()


async def flush_heatmaps(
    engine: AsyncEngine,
    config: SentinelConfig,
) -> int:
    """Persist live heatmap accumulators, restoring Redis if DB commit fails."""
    client = redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=3,
    )
    stored = 0
    try:
        async for session in get_session(engine):
            result = await session.execute(
                select(Camera.tenant_id, Camera.id).where(
                    Camera.deleted_at.is_(None)
                )
            )
            for tenant_id, camera_id in result:
                grid = await asyncio.to_thread(
                    flush_to_grid,
                    client,
                    tenant_id,
                    camera_id,
                )
                if grid is None:
                    continue
                now = datetime.now(timezone.utc)
                session.add(
                    HeatmapData(
                        tenant_id=tenant_id,
                        camera_id=camera_id,
                        period_start=now - timedelta(minutes=15),
                        period_end=now,
                        grid_rows=GRID_ROWS,
                        grid_cols=GRID_COLS,
                        grid_data=grid,
                        total_detections=sum(sum(row) for row in grid),
                    )
                )
                try:
                    await session.commit()
                    stored += 1
                except Exception:
                    await session.rollback()
                    await asyncio.to_thread(
                        _restore_heatmap,
                        client,
                        tenant_id,
                        camera_id,
                        grid,
                    )
                    logger.exception(
                        "Heatmap persistence failed for camera %s; counts restored",
                        camera_id,
                    )
    finally:
        client.close()
    return stored


async def _enforce_one_tenant(session, clips_root: Path, tenant_id: int, retention_days) -> int:
    effective_days = max(int(retention_days or 0), RETENTION_MIN_DAYS)
    protected_paths = await protected_evidence_paths(session, tenant_id)
    tenant_deleted = await asyncio.to_thread(
        cleanup_old_clips,
        str(clips_root / str(tenant_id)),
        effective_days,
        True,
        protected_paths,
    )
    await global_merkle_engine.append_block(
        session,
        tenant_id=tenant_id,
        action="retention.run",
        payload={
            "configured_days": retention_days,
            "effective_days": effective_days,
            "files_deleted": tenant_deleted,
            "protected_files": len(protected_paths),
        },
        commit=True,
    )
    stale_result = await session.execute(
        select(AlertClip)
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.tenant_id == tenant_id,
            AlertClip.recording_status == "ready",
        )
        .order_by(AlertClip.created_at)
        .limit(256)
    )
    stale_clips = stale_result.scalars().all()
    existence = await asyncio.to_thread(
        lambda: [
            Path(clip.file_path).is_file()
            for clip in stale_clips
        ]
    )
    changed = False
    for clip, exists in zip(stale_clips, existence, strict=True):
        if exists:
            continue
        clip.recording_status = "pruned"
        clip.failure_reason = "Removed by retention policy"
        clip.size_bytes = 0
        changed = True
    if changed:
        await session.commit()
    return tenant_deleted


async def enforce_tenant_retention(
    engine: AsyncEngine,
    config: SentinelConfig,
) -> int:
    """Apply each tenant's retention policy only within its own directory.

    Hardened against manipulation: the 7-day floor is enforced here as well as
    at the API, incident-linked and escalated evidence is never deleted, and
    every run is recorded in the tenant's append-only hash chain.
    """
    deleted = 0
    clips_root = Path(config.storage.clips_dir)
    async for session in get_session(engine):
        result = await session.execute(select(Tenant.id, Tenant.retention_days))
        for tenant_id, retention_days in result.all():
            try:
                deleted += await _enforce_one_tenant(
                    session, clips_root, tenant_id, retention_days
                )
            except Exception:
                # One tenant's failure must not skip retention for the rest.
                logger.exception("Retention failed for tenant %s", tenant_id)
                await session.rollback()
    return deleted


async def run_due_maintenance(
    state: MaintenanceState,
    engine: AsyncEngine,
    config: SentinelConfig,
) -> None:
    """Run due work without adding another resident Python service."""
    now = time.monotonic()
    if now - state.schedules_at >= 60:
        state.schedules_at = now
        await check_schedules(engine, config)
    if now - state.heatmaps_at >= 15 * 60:
        state.heatmaps_at = now
        await flush_heatmaps(engine, config)
    if now - state.footage_changes_at >= 60:
        state.footage_changes_at = now
        await run_due_footage_changes(engine, config)
    if now - state.retention_at >= 24 * 60 * 60:
        state.retention_at = now
        await enforce_tenant_retention(engine, config)
