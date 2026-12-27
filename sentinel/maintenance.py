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
from sentinel.footage.executor import (
    reconcile_pending_finalizations,
    run_due_footage_changes,
)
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
from sentinel.storage.cleanup_outbox import reconcile_cleanup_outbox
from sentinel.watchdog.recovery import cleanup_old_clips_async

logger = logging.getLogger("sentinel.maintenance")


VACUUM_FLAG = "vacuum_after_012"


def _sqlite_path(database_url: str) -> Path | None:
    prefix = "sqlite+aiosqlite:///"
    if not database_url.startswith(prefix):
        return None
    raw = database_url[len(prefix):].split("?", 1)[0].split("#", 1)[0]
    return Path(raw) if raw and raw != ":memory:" else None


async def pending_vacuum(engine: AsyncEngine) -> bool:
    from sqlalchemy import text  # noqa: PLC0415

    async with engine.connect() as connection:
        try:
            row = await connection.execute(
                text("SELECT 1 FROM maintenance_flags WHERE key = :key"), {"key": VACUUM_FLAG}
            )
        except Exception:
            return False
        return row.first() is not None


async def vacuum_if_pending(engine: AsyncEngine, config: SentinelConfig) -> str:
    """Run the deferred post-migration VACUUM (spec section E) when there is room.

    Returns "done", "not_pending", or "insufficient_space".
    """
    import shutil  # noqa: PLC0415

    if not await pending_vacuum(engine):
        return "not_pending"
    path = _sqlite_path(config.database.url)
    if path is not None and path.exists():
        size = path.stat().st_size
        if shutil.disk_usage(path.parent).free < 2 * size:
            logger.warning("Deferred VACUUM postponed: less than 2x the database size is free")
            return "insufficient_space"
    if path is None:
        return "not_pending"  # VACUUM only applies to the on-disk SQLite appliance database
    import aiosqlite  # noqa: PLC0415

    async with aiosqlite.connect(path, timeout=30) as db:
        for statement in ("PRAGMA secure_delete=ON", "VACUUM", "PRAGMA wal_checkpoint(TRUNCATE)"):
            cursor = await db.execute(statement)
            await cursor.fetchall()
            await cursor.close()
        cursor = await db.execute("DELETE FROM maintenance_flags WHERE key = ?", (VACUUM_FLAG,))
        await cursor.close()
        await db.commit()
    logger.info("Deferred post-migration VACUUM completed")
    return "done"


@dataclass
class MaintenanceState:
    vacuum_at: float = 0.0
    schedules_at: float = 0.0
    heatmaps_at: float = 0.0
    retention_at: float = 0.0
    footage_changes_at: float = 0.0
    cleanup_outbox_at: float = 0.0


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


async def _enforce_one_tenant(
    session, clips_root: Path, tenant_id: int, retention_days, config: SentinelConfig | None = None
) -> int:
    effective_days = max(int(retention_days or 0), RETENTION_MIN_DAYS)
    protected_paths = await protected_evidence_paths(session, tenant_id)
    cleanup_result = await cleanup_old_clips_async(
        str(clips_root / str(tenant_id)),
        effective_days,
        preserve_escalated=True,
        protected_paths=protected_paths,
        db_session=session,
        tenant_id=tenant_id,
        clips_root=str(clips_root),
        config=config,
    )
    tenant_deleted = int(cleanup_result["deleted"])
    await global_merkle_engine.append_block(
        session,
        tenant_id=tenant_id,
        action="retention.run",
        payload={
            "configured_days": retention_days,
            "effective_days": effective_days,
            "files_deleted": tenant_deleted,
            "files_enqueued": int(cleanup_result["enqueued"]),
            "failed_count": int(cleanup_result["failed_count"]),
            "failed_files": cleanup_result["failed_files"][:50],
            "protected_files": len(protected_paths),
        },
        commit=True,
    )
    resolved_protected = {
        str(Path(p).resolve()) for p in protected_paths if p
    }
    last_clip_id = 0
    changed = False
    while True:
        stale_result = await session.execute(
            select(AlertClip)
            .join(Alert, Alert.id == AlertClip.alert_id)
            .where(
                Alert.tenant_id == tenant_id,
                AlertClip.recording_status == "ready",
                AlertClip.id > last_clip_id,
            )
            .order_by(AlertClip.id.asc())
            .limit(256)
        )
        stale_clips = stale_result.scalars().all()
        if not stale_clips:
            break
        last_clip_id = stale_clips[-1].id
        existence = await asyncio.to_thread(
            lambda batch=stale_clips: [
                Path(clip.file_path).is_file()
                for clip in batch
            ]
        )
        for clip, exists in zip(stale_clips, existence, strict=True):
            if exists:
                continue
            clip_resolved = str(Path(clip.file_path).resolve())
            if clip.file_path in protected_paths or clip_resolved in resolved_protected:
                clip.recording_status = "missing_evidence"
                clip.failure_reason = "Protected evidence file missing from storage"
                logger.critical(
                    "Protected evidence clip %s (alert %s, tenant %s) is missing: %s",
                    clip.id,
                    clip.alert_id,
                    tenant_id,
                    clip.file_path,
                )
                await global_merkle_engine.append_block(
                    session,
                    tenant_id=tenant_id,
                    action="evidence.missing",
                    payload={
                        "clip_id": clip.id,
                        "alert_id": clip.alert_id,
                        "file": Path(clip.file_path).name,
                    },
                    commit=False,
                )
            else:
                clip.recording_status = "pruned"
                clip.failure_reason = "Removed by retention policy"
                clip.size_bytes = 0
            changed = True
    if changed:
        await session.commit()
    # Early Warning: shadow/timeline-only events and clips, samples, orphan DPIAs.
    from sentinel.patterns.retention import apply_pattern_retention  # noqa: PLC0415
    from sentinel.patterns.storage import dpia_root  # noqa: PLC0415

    await apply_pattern_retention(session, tenant_id, retention_days, dpia_root=dpia_root())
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
                    session, clips_root, tenant_id, retention_days, config=config
                )
            except Exception:
                # One tenant's failure must not skip retention for the rest.
                logger.exception("Retention failed for tenant %s", tenant_id)
                await session.rollback()
    return deleted


async def _reconcile_cleanup_and_finalizations(
    engine: AsyncEngine,
    config: SentinelConfig,
) -> dict[str, int]:
    """Process due cleanup outbox items and advance any pending footage finalizations."""
    summary = await reconcile_cleanup_outbox(engine, config)
    reconciled = await reconcile_pending_finalizations(engine, config)
    return {**summary, "finalized_requests": reconciled["finalized"]}


async def run_due_maintenance(
    state: MaintenanceState,
    engine: AsyncEngine,
    config: SentinelConfig,
) -> None:
    """Run due work without adding another resident Python service."""
    now = time.monotonic()
    tasks = (
        ("vacuum_at", 60 * 60, vacuum_if_pending),
        ("schedules_at", 60, check_schedules),
        ("heatmaps_at", 15 * 60, flush_heatmaps),
        ("footage_changes_at", 60, run_due_footage_changes),
        ("cleanup_outbox_at", 60, _reconcile_cleanup_and_finalizations),
        ("retention_at", 24 * 60 * 60, enforce_tenant_retention),
    )
    for attr, interval_s, fn in tasks:
        if now - getattr(state, attr) >= interval_s:
            try:
                await fn(engine, config)
            except Exception:
                retry_delay_s = min(float(interval_s), 60.0)
                setattr(state, attr, now - float(interval_s) + retry_delay_s)
                logger.exception(
                    "Maintenance task %s failed; retrying in %.0fs",
                    fn.__name__,
                    retry_delay_s,
                )
            else:
                setattr(state, attr, now)
