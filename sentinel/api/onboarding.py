"""Interactive Guided Onboarding Wizard API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.models.user import User
from sentinel.services.onboarding import global_onboarding_service
from sentinel.utils.json_data import validate_json_data

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


class StepPayload(BaseModel):
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_data_bounds(self) -> StepPayload:
        validate_json_data(self.data)
        return self


@router.get("/status", summary="Get onboarding wizard status and current step")
async def get_onboarding_status(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve the current operator first-run onboarding progress."""
    progress = await global_onboarding_service.get_or_create_progress(db, current_user.tenant_id)
    return {
        "is_completed": progress.is_completed,
        "current_step": progress.current_step,
        "completed_steps": progress.completed_steps or [],
        "step_data": progress.step_data or {},
        "completed_at": progress.completed_at.isoformat() if progress.completed_at else None,
        "steps": global_onboarding_service.STEPS_DEFINITION,
    }


@router.post("/step/{step_id}", summary="Save step data and advance wizard")
async def save_onboarding_step(
    step_id: int,
    payload: StepPayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Save configuration for a specific onboarding step (1 to 5)."""
    require_owner(current_user)

    if not (1 <= step_id <= 5):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Step ID must be an integer between 1 and 5",
        )

    progress = await global_onboarding_service.save_step(
        db=db,
        tenant_id=current_user.tenant_id,
        step_id=step_id,
        step_payload=payload.data,
    )
    return {
        "status": "success",
        "current_step": progress.current_step,
        "completed_steps": progress.completed_steps,
        "progress": progress.to_dict(),
    }


@router.post("/complete", summary="Finalize onboarding wizard")
async def complete_onboarding(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Mark onboarding as complete."""
    require_owner(current_user)
    progress = await global_onboarding_service.complete_wizard(db, current_user.tenant_id)
    return {
        "status": "completed",
        "progress": progress.to_dict(),
    }


@router.post("/reset", summary="Reset onboarding wizard")
async def reset_onboarding(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Reset wizard back to step 1 for re-configuration."""
    require_owner(current_user)
    progress = await global_onboarding_service.reset_wizard(db, current_user.tenant_id)
    return {
        "status": "reset",
        "progress": progress.to_dict(),
    }
