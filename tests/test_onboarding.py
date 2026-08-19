"""Unit tests for Interactive Guided Onboarding Wizard Service."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sentinel.services.onboarding import OnboardingService


@pytest.mark.asyncio
async def test_onboarding_service_lifecycle(db_engine):
    engine, tenant, _ = db_engine
    async with AsyncSession(engine) as db:
        tenant_id = tenant.id

        # 1. Initial status
        prog1 = await OnboardingService.get_or_create_progress(db, tenant_id)
        assert prog1.is_completed is False
        assert prog1.current_step == 1
        assert prog1.completed_steps == []

        # 2. Save Step 1: System setup
        prog2 = await OnboardingService.save_step(
            db=db,
            tenant_id=tenant_id,
            step_id=1,
            step_payload={"system_title": "HQ Sentinel Node", "timezone": "America/New_York"},
        )
        assert 1 in prog2.completed_steps
        assert prog2.current_step == 2
        assert prog2.step_data["step_1"]["system_title"] == "HQ Sentinel Node"

        # 3. Save Step 2: Camera discovery
        prog3 = await OnboardingService.save_step(
            db=db,
            tenant_id=tenant_id,
            step_id=2,
            step_payload={"camera_name": "Main Gate", "source_uri": "rtsp://10.0.0.10/live"},
        )
        assert 2 in prog3.completed_steps
        assert prog3.current_step == 3

        # 4. Complete wizard
        prog_done = await OnboardingService.complete_wizard(db, tenant_id)
        assert prog_done.is_completed is True
        assert prog_done.completed_at is not None

        # 5. Reset wizard
        prog_reset = await OnboardingService.reset_wizard(db, tenant_id)
        assert prog_reset.is_completed is False
        assert prog_reset.current_step == 1
        assert prog_reset.completed_steps == []
