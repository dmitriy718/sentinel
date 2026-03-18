"""Camera profile CRUD endpoints — create, list, update, delete, activate."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.profiles.templates import PROFILE_TEMPLATES

logger = logging.getLogger("sentinel.api.profiles")

router = APIRouter(tags=["profiles"])

MAX_PROFILES_PER_CAMERA = 10


# --- Schemas ---

class ProfileCreate(BaseModel):
    template: str
    name: str | None = None


class ProfileUpdate(BaseModel):
    name: str | None = None
    config: dict | None = None


class ProfileResponse(BaseModel):
    id: int
    camera_id: int
    name: str
    template: str
    is_active: bool
    config: dict | None
    zone_count: int
    created_at: str
    updated_at: str

    model_config = ConfigDict(from_attributes=True)


# --- Helpers ---

async def _get_tenant_camera(
    camera_id: int, tenant_id: int, session: AsyncSession
) -> Camera:
    """Return camera if it belongs to the tenant, else raise 404."""
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == tenant_id)
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


async def _get_profile_for_tenant(
    profile_id: int, tenant_id: int, session: AsyncSession
) -> CameraProfile:
    """Return profile if the owning camera belongs to the tenant, else raise 404."""
    cam_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == tenant_id)
    )
    cam_ids = [row[0] for row in cam_result.all()]

    result = await session.execute(
        select(CameraProfile).where(
            CameraProfile.id == profile_id, CameraProfile.camera_id.in_(cam_ids)
        )
    )
    profile = result.scalar_one_or_none()
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile


async def _profile_to_response(profile: CameraProfile, session: AsyncSession) -> dict:
    """Convert a CameraProfile ORM object to a response dict with zone_count."""
    count_result = await session.execute(
        select(func.count()).select_from(Zone).where(Zone.profile_id == profile.id)
    )
    zone_count = count_result.scalar() or 0

    return {
        "id": profile.id,
        "camera_id": profile.camera_id,
        "name": profile.name,
        "template": profile.template,
        "is_active": profile.is_active,
        "config": profile.config,
        "zone_count": zone_count,
        "created_at": profile.created_at.isoformat() if profile.created_at else "",
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else "",
    }


# --- Endpoints ---

@router.post(
    "/api/cameras/{camera_id}/profiles",
    response_model=ProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_profile(
    camera_id: int,
    body: ProfileCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    await _get_tenant_camera(camera_id, user.tenant_id, session)

    # Validate template
    template = PROFILE_TEMPLATES.get(body.template)
    if template is None:
        raise HTTPException(status_code=400, detail="Invalid template")

    # Enforce max profiles per camera
    count_result = await session.execute(
        select(func.count())
        .select_from(CameraProfile)
        .where(CameraProfile.camera_id == camera_id)
    )
    current_count = count_result.scalar() or 0
    if current_count >= MAX_PROFILES_PER_CAMERA:
        raise HTTPException(
            status_code=409,
            detail=f"Maximum of {MAX_PROFILES_PER_CAMERA} profiles per camera reached",
        )

    profile = CameraProfile(
        camera_id=camera_id,
        name=body.name or template.display_name,
        template=body.template,
        config=template.default_config or None,
    )
    session.add(profile)
    await session.commit()
    await session.refresh(profile)
    return await _profile_to_response(profile, session)


@router.get(
    "/api/cameras/{camera_id}/profiles",
    response_model=list[ProfileResponse],
)
async def list_profiles(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    await _get_tenant_camera(camera_id, user.tenant_id, session)

    result = await session.execute(
        select(CameraProfile).where(CameraProfile.camera_id == camera_id)
    )
    profiles = result.scalars().all()
    return [await _profile_to_response(p, session) for p in profiles]


@router.patch(
    "/api/profiles/{profile_id}",
    response_model=ProfileResponse,
)
async def update_profile(
    profile_id: int,
    body: ProfileUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    profile = await _get_profile_for_tenant(profile_id, user.tenant_id, session)

    if body.name is not None:
        profile.name = body.name
    if body.config is not None:
        profile.config = body.config

    await session.commit()
    await session.refresh(profile)
    return await _profile_to_response(profile, session)


@router.post(
    "/api/profiles/{profile_id}/activate",
    response_model=ProfileResponse,
)
async def activate_profile(
    profile_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    profile = await _get_profile_for_tenant(profile_id, user.tenant_id, session)

    # Deactivate currently active profile(s) for this camera.
    # Flush deactivation BEFORE activating the new profile to avoid
    # SQLite partial-unique-index violation from non-deterministic
    # ORM flush ordering (the index checks per-statement, not per-txn).
    active_result = await session.execute(
        select(CameraProfile).where(
            CameraProfile.camera_id == profile.camera_id,
            CameraProfile.is_active.is_(True),
        )
    )
    for active in active_result.scalars().all():
        active.is_active = False
    await session.flush()

    profile.is_active = True

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Another profile switch is in progress, please retry",
        )

    await session.refresh(profile)

    # Publish zone-reload signal (best-effort)
    try:
        import redis as redis_lib

        config = load_config()
        r = redis_lib.from_url(config.redis.url)
        r.publish(f"sentinel:zone-reload:{profile.camera_id}", "reload")
        r.close()
    except Exception:
        logger.warning(
            "Failed to publish zone-reload for camera %s", profile.camera_id
        )

    return await _profile_to_response(profile, session)


@router.delete(
    "/api/profiles/{profile_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_profile(
    profile_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    profile = await _get_profile_for_tenant(profile_id, user.tenant_id, session)

    # Cannot delete last profile for a camera
    count_result = await session.execute(
        select(func.count())
        .select_from(CameraProfile)
        .where(CameraProfile.camera_id == profile.camera_id)
    )
    total = count_result.scalar() or 0
    if total <= 1:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete the last profile for a camera",
        )

    await session.delete(profile)
    await session.commit()
