"""Interactive Guided Onboarding Wizard Service."""

from __future__ import annotations

import datetime
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.onboarding import OnboardingProgress

logger = logging.getLogger("sentinel.services.onboarding")


class OnboardingService:
    """Manages multi-step guided operator onboarding state and data persistence."""

    STEPS_DEFINITION = [
        {"step": 1, "title": "System & Node Setup", "key": "system_setup"},
        {"step": 2, "title": "Camera Discovery & Ingest", "key": "camera_discovery"},
        {"step": 3, "title": "Industry Profile Selection", "key": "profile_selection"},
        {"step": 4, "title": "Interactive Zone Calibration", "key": "zone_calibration"},
        {"step": 5, "title": "Alerts & Notification Routing", "key": "notification_routing"},
    ]

    @classmethod
    async def get_or_create_progress(
        cls,
        db: AsyncSession,
        tenant_id: int,
    ) -> OnboardingProgress:
        """Fetch or initialize the onboarding tracking record for a tenant."""
        res = await db.execute(
            select(OnboardingProgress).where(OnboardingProgress.tenant_id == tenant_id)
        )
        progress = res.scalar_one_or_none()
        if not progress:
            progress = OnboardingProgress(
                tenant_id=tenant_id,
                current_step=1,
                completed_steps=[],
                step_data={},
                is_completed=False,
            )
            db.add(progress)
            await db.commit()
            await db.refresh(progress)
        return progress

    @classmethod
    async def save_step(
        cls,
        db: AsyncSession,
        tenant_id: int,
        step_id: int,
        step_payload: dict[str, Any],
    ) -> OnboardingProgress:
        """Persist step parameters and advance wizard state machine."""
        if not (1 <= step_id <= 5):
            raise ValueError("Step ID must be between 1 and 5.")

        progress = await cls.get_or_create_progress(db, tenant_id)

        # Update step data
        current_data = dict(progress.step_data or {})
        current_data[f"step_{step_id}"] = step_payload
        progress.step_data = current_data

        # Update completed steps list
        completed = list(progress.completed_steps or [])
        if step_id not in completed:
            completed.append(step_id)
            completed.sort()
        progress.completed_steps = completed

        # Advance current step
        if step_id < 5:
            progress.current_step = step_id + 1
        else:
            progress.current_step = 5

        await db.commit()
        await db.refresh(progress)
        return progress

    @classmethod
    async def complete_wizard(
        cls,
        db: AsyncSession,
        tenant_id: int,
    ) -> OnboardingProgress:
        """Finalize the onboarding wizard."""
        progress = await cls.get_or_create_progress(db, tenant_id)
        progress.is_completed = True
        progress.completed_at = datetime.datetime.now(datetime.timezone.utc)
        await db.commit()
        await db.refresh(progress)
        return progress

    @classmethod
    async def reset_wizard(
        cls,
        db: AsyncSession,
        tenant_id: int,
    ) -> OnboardingProgress:
        """Reset wizard state to step 1 for operator reconfiguration."""
        progress = await cls.get_or_create_progress(db, tenant_id)
        progress.is_completed = False
        progress.current_step = 1
        progress.completed_steps = []
        progress.completed_at = None
        await db.commit()
        await db.refresh(progress)
        return progress


global_onboarding_service = OnboardingService()
