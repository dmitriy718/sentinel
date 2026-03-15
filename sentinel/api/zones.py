"""Zone CRUD endpoints — create, list, update, delete polygon zones."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.constants import VALID_ZONE_TYPES
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.user import User
from sentinel.models.zone import Zone

router = APIRouter(prefix="/api/zones", tags=["zones"])


class ZoneCreate(BaseModel):
    profile_id: int
    camera_id: int | None = None
    name: str
    zone_type: str
    polygon: list[list[float]]
    config: dict | None = None
    is_enabled: bool = True

    from pydantic import model_validator

    @model_validator(mode="after")
    def validate_fields(self):
        if self.zone_type not in VALID_ZONE_TYPES:
            raise ValueError(f"zone_type must be one of: {', '.join(sorted(VALID_ZONE_TYPES))}")
        if len(self.polygon) < 2:
            raise ValueError("polygon must have at least 2 points")
        for point in self.polygon:
            if len(point) != 2:
                raise ValueError("each polygon point must be [x, y]")
            if not (0 <= point[0] <= 1 and 0 <= point[1] <= 1):
                raise ValueError("polygon coordinates must be normalized 0-1")
        return self


class ZoneResponse(BaseModel):
    id: int
    camera_id: int
    profile_id: int | None
    name: str
    zone_type: str
    polygon: list[list[float]]
    config: dict | None
    is_enabled: bool

    class Config:
        from_attributes = True


class ZoneUpdate(BaseModel):
    name: str | None = None
    polygon: list[list[float]] | None = None
    config: dict | None = None
    is_enabled: bool | None = None


@router.post("", response_model=ZoneResponse, status_code=status.HTTP_201_CREATED)
async def create_zone(
    body: ZoneCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)

    # Resolve camera_id from profile if not provided
    if body.camera_id is None:
        profile_result = await session.execute(
            select(CameraProfile).where(CameraProfile.id == body.profile_id)
        )
        profile = profile_result.scalar_one_or_none()
        if profile is None:
            raise HTTPException(status_code=404, detail="Profile not found")
        camera_id = profile.camera_id
    else:
        camera_id = body.camera_id

    # Verify camera belongs to user's tenant
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == user.tenant_id)
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    zone = Zone(
        camera_id=camera_id,
        profile_id=body.profile_id,
        name=body.name,
        zone_type=body.zone_type,
        polygon=body.polygon,
        config=body.config,
        is_enabled=body.is_enabled,
    )
    session.add(zone)
    await session.commit()
    await session.refresh(zone)
    return zone


@router.get("", response_model=list[ZoneResponse])
async def list_zones(
    camera_id: int | None = None,
    profile_id: int | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    # Get cameras for this tenant
    cam_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == user.tenant_id)
    )
    cam_ids = [row[0] for row in cam_result.all()]

    query = select(Zone).where(Zone.camera_id.in_(cam_ids))
    if camera_id is not None:
        query = query.where(Zone.camera_id == camera_id)
    if profile_id is not None:
        query = query.where(Zone.profile_id == profile_id)

    result = await session.execute(query)
    return result.scalars().all()


@router.patch("/{zone_id}", response_model=ZoneResponse)
async def update_zone(
    zone_id: int,
    body: ZoneUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    # Verify zone belongs to user's tenant
    cam_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == user.tenant_id)
    )
    cam_ids = [row[0] for row in cam_result.all()]

    result = await session.execute(
        select(Zone).where(Zone.id == zone_id, Zone.camera_id.in_(cam_ids))
    )
    zone = result.scalar_one_or_none()
    if zone is None:
        raise HTTPException(status_code=404, detail="Zone not found")

    if body.name is not None:
        zone.name = body.name
    if body.polygon is not None:
        zone.polygon = body.polygon
    if body.config is not None:
        zone.config = body.config
    if body.is_enabled is not None:
        zone.is_enabled = body.is_enabled

    await session.commit()
    await session.refresh(zone)
    return zone


@router.delete("/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_zone(
    zone_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    cam_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == user.tenant_id)
    )
    cam_ids = [row[0] for row in cam_result.all()]

    result = await session.execute(
        select(Zone).where(Zone.id == zone_id, Zone.camera_id.in_(cam_ids))
    )
    zone = result.scalar_one_or_none()
    if zone is None:
        raise HTTPException(status_code=404, detail="Zone not found")

    await session.delete(zone)
    await session.commit()
