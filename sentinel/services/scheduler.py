"""Profile scheduler — checks schedule rules every minute and auto-activates profiles."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import redis as redis_lib
from sqlalchemy import select, update

from sentinel.config import load_config
from sentinel.models.base import get_engine, get_session
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.schedule import ProfileSchedule

logger = logging.getLogger("sentinel.services.scheduler")


def _time_in_range(start: str, end: str, now_str: str) -> bool:
    """Check if now_str (HH:MM) falls within [start, end).

    Handles overnight ranges like 22:00-06:00.
    """
    if start <= end:
        return start <= now_str < end
    # Overnight range
    return now_str >= start or now_str < end


async def check_schedules() -> None:
    """Evaluate all enabled schedule rules and activate matching profiles."""
    config = load_config()
    engine = get_engine(config.database.url)

    try:
        async for session in get_session(engine):
            now = datetime.now(timezone.utc)
            current_time = now.strftime("%H:%M")
            current_day = str(now.weekday())  # 0=Mon

            result = await session.execute(
                select(ProfileSchedule).where(ProfileSchedule.is_enabled.is_(True))
            )
            schedules = result.scalars().all()

            for schedule in schedules:
                days = schedule.days_of_week.split(",")
                if current_day not in days:
                    continue

                if not _time_in_range(schedule.start_time, schedule.end_time, current_time):
                    continue

                # Check if profile is already active (lock row to prevent race)
                prof_result = await session.execute(
                    select(CameraProfile)
                    .where(CameraProfile.id == schedule.profile_id)
                    .with_for_update()
                )
                profile = prof_result.scalar_one_or_none()
                if profile is None or profile.is_active:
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

                # Publish zone-reload signal
                r = redis_lib.from_url(config.redis.url)
                try:
                    r.publish(
                        f"sentinel:zone-reload:{schedule.camera_id}", "reload"
                    )
                except Exception:
                    logger.warning(
                        "Failed to publish zone-reload for camera %s",
                        schedule.camera_id,
                    )
                finally:
                    r.close()

                logger.info(
                    "Schedule activated profile %s for camera %s (%s-%s)",
                    schedule.profile_id,
                    schedule.camera_id,
                    schedule.start_time,
                    schedule.end_time,
                )
    finally:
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
