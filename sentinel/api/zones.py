"""Zone CRUD endpoints — create, list, update, delete polygon zones."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.models.zone import Zone

router = APIRouter(prefix="/api/zones", tags=["zones"])


class ZoneCreate(BaseModel):
    camera_id: int
    name: str
    zone_type: str  # restricted, parking_spot, entry_line, merchandise, checkout, property
    polygon: list[list[float]]  # [[x,y], [x,y], ...] normalized 0-1
    config: dict | None = None
    is_enabled: bool = True


class ZoneResponse(BaseModel):
    id: int
    camera_id: int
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
    # Verify camera belongs to user's tenant
    result = await session.execute(
        select(Camera).where(Camera.id == body.camera_id, Camera.tenant_id == user.tenant_id)
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    zone = Zone(
        camera_id=body.camera_id,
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
