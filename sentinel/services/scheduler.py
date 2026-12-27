"""Profile scheduler — checks schedule rules every minute and auto-activates profiles."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import redis.asyncio as async_redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.config import SentinelConfig, load_config
from sentinel.capabilities import profile_is_supported
from sentinel.models.base import get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant

logger = logging.getLogger("sentinel.services.scheduler")


def _time_in_range(start: str, end: str, now_str: str) -> bool:
    """Check if now_str (HH:MM) falls within [start, end).

    Handles overnight ranges like 22:00-06:00.
    """
    if start <= end:
        return start <= now_str < end
    # Overnight range
    return now_str >= start or now_str < end


def _schedule_is_active(
    days_of_week: str,
    start: str,
    end: str,
    local_now: datetime,
) -> bool:
    """Evaluate a range, assigning post-midnight hours to the start day."""
    now_str = local_now.strftime("%H:%M")
    relevant_day = local_now.weekday()
    if start > end and now_str < end:
        relevant_day = (relevant_day - 1) % 7
    return (
        str(relevant_day) in {tok.strip() for tok in days_of_week.split(",")}
        and _time_in_range(start, end, now_str)
    )


async def check_schedules(
    engine: AsyncEngine | None = None,
    config: SentinelConfig | None = None,
) -> None:
    """Evaluate all enabled schedule rules and activate matching profiles."""
    config = config or load_config()
    owns_engine = engine is None
    engine = engine or get_engine(config.database.url)
    redis_client = async_redis.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=3,
    )

    try:
        async for session in get_session(engine):
            result = await session.execute(
                select(ProfileSchedule, Tenant.timezone)
                .join(Tenant, Tenant.id == ProfileSchedule.tenant_id)
                .join(
                    Camera,
                    (Camera.id == ProfileSchedule.camera_id)
                    & (Camera.tenant_id == ProfileSchedule.tenant_id)
                    & Camera.deleted_at.is_(None),
                )
                .where(ProfileSchedule.is_enabled.is_(True))
            )
            schedules = result.all()

            for schedule, timezone_name in schedules:
                try:
                    try:
                        local_now = datetime.now(ZoneInfo(timezone_name or "UTC"))
                    except ZoneInfoNotFoundError:
                        logger.error(
                            "Tenant %s has invalid timezone %r; using UTC",
                            schedule.tenant_id,
                            timezone_name,
                        )
                        local_now = datetime.now(timezone.utc)
                    if not _schedule_is_active(
                        schedule.days_of_week,
                        schedule.start_time,
                        schedule.end_time,
                        local_now,
                    ):
                        continue

                    # Check if profile belongs to this camera and is not already active
                    prof_result = await session.execute(
                        select(CameraProfile)
                        .where(
                            CameraProfile.id == schedule.profile_id,
                            CameraProfile.camera_id == schedule.camera_id,
                        )
                        .with_for_update()
                    )
                    profile = prof_result.scalar_one_or_none()
                    if profile is None or profile.is_active:
                        continue
                    if not profile_is_supported(config, profile.template):
                        logger.warning(
                            "Skipped unsupported scheduled profile %s (%s)",
                            profile.id,
                            profile.template,
                        )
                        continue

                    # Deactivate all profiles for this camera
                    await session.execute(
                        update(CameraProfile)
                        .where(
                            CameraProfile.camera_id == schedule.camera_id,
                            CameraProfile.is_active.is_(True),
                        )
                        .values(is_active=False)
                    )

                    # Activate the scheduled profile
                    profile.is_active = True
                    await session.commit()

                    # Publish zone-reload signal using shared timeout-configured client
                    try:
                        await redis_client.publish(
                            f"sentinel:zone-reload:{schedule.camera_id}", "reload"
                        )
                    except Exception:
                        logger.warning(
                            "Failed to publish zone-reload for camera %s",
                            schedule.camera_id,
                        )

                    logger.info(
                        "Schedule activated profile %s for camera %s (%s-%s)",
                        schedule.profile_id,
                        schedule.camera_id,
                        schedule.start_time,
                        schedule.end_time,
                    )
                except Exception:
                    await session.rollback()
                    logger.exception(
                        "Failed to process schedule %s (camera %s); continuing",
                        schedule.id,
                        schedule.camera_id,
                    )
    finally:
        try:
            await redis_client.aclose()
        except Exception:
            pass
        if owns_engine:
            await engine.dispose()


async def run_scheduler_loop() -> None:
    """Run the schedule checker every 60 seconds."""
    logger.info("Profile scheduler started")
    while True:
        try:
            await check_schedules()
        except Exception:
            logger.exception("Schedule check failed")
        await asyncio.sleep(60)
