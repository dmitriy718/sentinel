"""Profile schedule endpoints — CRUD for automatic profile switching rules."""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.user import User

logger = logging.getLogger("sentinel.api.schedules")

router = APIRouter(prefix="/api/schedules", tags=["schedules"])

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ScheduleCreate(BaseModel):
    profile_id: int
    camera_id: int
    start_time: str  # "HH:MM"
    end_time: str  # "HH:MM"
    days_of_week: str = "0,1,2,3,4,5,6"

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_time(cls, v: str) -> str:
        if not TIME_RE.match(v):
            raise ValueError("Time must be in HH:MM format (00:00–23:59)")
        return v

    @field_validator("days_of_week")
    @classmethod
    def validate_days(cls, v: str) -> str:
        parts = [part.strip() for part in v.split(",")]
        if not parts or len(parts) != len(set(parts)):
            raise ValueError("days_of_week cannot be empty or contain duplicates")
        for p in parts:
            if p not in {"0", "1", "2", "3", "4", "5", "6"}:
                raise ValueError("days_of_week must be comma-separated 0-6 (Mon-Sun)")
        return ",".join(sorted(parts, key=int))

    @model_validator(mode="after")
    def validate_range(self):
        if self.start_time == self.end_time:
            raise ValueError("start_time and end_time must be different")
        return self


class ScheduleUpdate(BaseModel):
    start_time: str | None = None
    end_time: str | None = None
    days_of_week: str | None = None
    is_enabled: bool | None = None

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_time(cls, v: str | None) -> str | None:
        if v is not None and not TIME_RE.match(v):
            raise ValueError("Time must be in HH:MM format (00:00–23:59)")
        return v

    @field_validator("days_of_week")
    @classmethod
    def validate_days(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return ScheduleCreate.validate_days(value)


class ScheduleResponse(BaseModel):
    id: int
    profile_id: int
    camera_id: int
    start_time: str
    end_time: str
    days_of_week: str
    is_enabled: bool
    created_at: str

    model_config = ConfigDict(from_attributes=True)


@router.post("", response_model=ScheduleResponse, status_code=status.HTTP_201_CREATED)
async def create_schedule(
    body: ScheduleCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)

    # Verify active camera belongs to tenant
    cam_result = await session.execute(
        select(Camera).where(
            Camera.id == body.camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if cam_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Verify profile belongs to camera
    prof_result = await session.execute(
        select(CameraProfile).where(
            CameraProfile.id == body.profile_id,
            CameraProfile.camera_id == body.camera_id,
        )
    )
    if prof_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Profile not found for this camera")

    gated = await gate_coverage_change(
        session, user, "schedule.create", body=body, target={},
        summary=f"{body.days_of_week} {body.start_time}-{body.end_time}",
    )
    if gated is not None:
        return gated

    schedule = ProfileSchedule(
        profile_id=body.profile_id,
        camera_id=body.camera_id,
        tenant_id=user.tenant_id,
        start_time=body.start_time,
        end_time=body.end_time,
        days_of_week=body.days_of_week,
    )
    session.add(schedule)
    await session.commit()
    await session.refresh(schedule)
    return _to_response(schedule)


@router.get("", response_model=list[ScheduleResponse])
async def list_schedules(
    camera_id: int | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = (
        select(ProfileSchedule)
        .join(Camera, Camera.id == ProfileSchedule.camera_id)
        .where(
            ProfileSchedule.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if camera_id is not None:
        query = query.where(ProfileSchedule.camera_id == camera_id)

    result = await session.execute(query)
    return [_to_response(s) for s in result.scalars().all()]


@router.patch("/{schedule_id}", response_model=ScheduleResponse)
async def update_schedule(
    schedule_id: int,
    body: ScheduleUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    schedule = await _get_schedule(schedule_id, user.tenant_id, session)

    new_start = body.start_time if body.start_time is not None else schedule.start_time
    new_end = body.end_time if body.end_time is not None else schedule.end_time
    if new_start == new_end:
        raise HTTPException(
            status_code=422,
            detail="start_time and end_time must be different",
        )
    gated = await gate_coverage_change(
        session, user, "schedule.update",
        target={"schedule_id": schedule_id}, body=body, summary=f"Schedule {schedule_id}",
    )
    if gated is not None:
        return gated

    if body.start_time is not None:
        schedule.start_time = body.start_time
    if body.end_time is not None:
        schedule.end_time = body.end_time
    if body.days_of_week is not None:
        schedule.days_of_week = body.days_of_week
    if body.is_enabled is not None:
        schedule.is_enabled = body.is_enabled
    if schedule.start_time == schedule.end_time:
        raise HTTPException(
            status_code=422,
            detail="start_time and end_time must be different",
        )

    await session.commit()
    await session.refresh(schedule)
    return _to_response(schedule)


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(
    schedule_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    schedule = await _get_schedule(schedule_id, user.tenant_id, session)
    gated = await gate_coverage_change(
        session, user, "schedule.delete",
        target={"schedule_id": schedule_id}, summary=f"Schedule {schedule_id}",
    )
    if gated is not None:
        return gated
    await session.delete(schedule)
    await session.commit()


async def _get_schedule(
    schedule_id: int, tenant_id: int, session: AsyncSession
) -> ProfileSchedule:
    result = await session.execute(
        select(ProfileSchedule)
        .join(Camera, Camera.id == ProfileSchedule.camera_id)
        .where(
            ProfileSchedule.id == schedule_id,
            ProfileSchedule.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    schedule = result.scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule


def _to_response(schedule: ProfileSchedule) -> dict:
    return {
        "id": schedule.id,
        "profile_id": schedule.profile_id,
        "camera_id": schedule.camera_id,
        "start_time": schedule.start_time,
        "end_time": schedule.end_time,
        "days_of_week": schedule.days_of_week,
        "is_enabled": schedule.is_enabled,
        "created_at": schedule.created_at.isoformat() if schedule.created_at else "",
    }
