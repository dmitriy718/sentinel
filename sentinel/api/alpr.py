"""ALPR API — license plate reads, search, and vehicle-of-interest management."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_ready_capability,
    require_write_access,
)
from sentinel.api.provenance import resolve_tenant_clip_path
from sentinel.config import load_config
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.user import User

alpr_capability = require_ready_capability("alpr")

router = APIRouter(
    prefix="/api/alpr",
    tags=["alpr"],
    dependencies=[Depends(alpr_capability)],
)


# --- Schemas ---

class PlateReadResponse(BaseModel):
    id: int
    camera_id: int
    plate_text: str
    confidence: float
    direction: str | None
    thumbnail_path: str | None
    created_at: str

    model_config = ConfigDict(from_attributes=True)


class VOICreate(BaseModel):
    plate_text: str = Field(..., min_length=1, max_length=20)
    label: str = Field(..., min_length=1, max_length=100)
    alert_on_sight: bool = True
    notes: str | None = Field(default=None, max_length=500)


class VOIResponse(BaseModel):
    id: int
    plate_text: str
    label: str
    alert_on_sight: bool
    notes: str | None
    created_at: str

    model_config = ConfigDict(from_attributes=True)


class PlateStatsResponse(BaseModel):
    total_reads_today: int
    unique_plates_today: int
    total_reads_week: int
    voi_matches_today: int


# --- Plate Reads ---

@router.get("/reads", response_model=list[PlateReadResponse])
async def list_plate_reads(
    camera_id: int | None = Query(None),
    plate: str | None = Query(None, max_length=20, description="Search by plate text (partial match)"),
    hours: int = Query(24, ge=1, le=168),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List recent plate reads with optional filtering."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(PlateRead).where(
        PlateRead.tenant_id == user.tenant_id,
        PlateRead.created_at >= cutoff,
    )

    if camera_id is not None:
        query = query.where(PlateRead.camera_id == camera_id)
    if plate is not None:
        query = query.where(PlateRead.plate_text.contains(plate.upper()))

    query = query.order_by(PlateRead.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(query)

    return [
        PlateReadResponse(
            id=r.id,
            camera_id=r.camera_id,
            plate_text=r.plate_text,
            confidence=r.confidence,
            direction=r.direction,
            thumbnail_path=(
                f"/api/alpr/reads/{r.id}/thumbnail"
                if r.thumbnail_path
                else None
            ),
            created_at=r.created_at.isoformat() if r.created_at else "",
        )
        for r in result.scalars().all()
    ]


@router.get("/reads/{read_id}/thumbnail")
async def get_plate_read_thumbnail(
    read_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Serve a confined license-plate crop thumbnail belonging to the caller's tenant."""
    row = await session.scalar(
        select(PlateRead).where(
            PlateRead.id == read_id,
            PlateRead.tenant_id == user.tenant_id,
        )
    )
    if row is None or not row.thumbnail_path:
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    resolved = resolve_tenant_clip_path(
        row.thumbnail_path,
        clips_dir=load_config().storage.clips_dir,
        tenant_id=user.tenant_id,
    )
    if resolved is None:
        raise HTTPException(status_code=404, detail="Thumbnail file not found")
    media = "image/png" if resolved.suffix.lower() == ".png" else "image/jpeg"
    return FileResponse(
        resolved,
        media_type=media,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"},
    )


@router.get("/stats", response_model=PlateStatsResponse)
async def get_plate_stats(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get ALPR statistics summary."""
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=7)

    # Total reads today
    today_count = await session.execute(
        select(func.count(PlateRead.id)).where(
            PlateRead.tenant_id == user.tenant_id,
            PlateRead.created_at >= today_start,
        )
    )

    # Unique plates today
    unique_today = await session.execute(
        select(func.count(func.distinct(PlateRead.plate_text))).where(
            PlateRead.tenant_id == user.tenant_id,
            PlateRead.created_at >= today_start,
        )
    )

    # Total reads this week
    week_count = await session.execute(
        select(func.count(PlateRead.id)).where(
            PlateRead.tenant_id == user.tenant_id,
            PlateRead.created_at >= week_start,
        )
    )

    # VOI matches today
    voi_result = await session.execute(
        select(VehicleOfInterest.plate_text).where(
            VehicleOfInterest.tenant_id == user.tenant_id
        )
    )
    voi_plates = {row[0] for row in voi_result.all()}

    voi_match_count = 0
    if voi_plates:
        voi_match_result = await session.execute(
            select(func.count(PlateRead.id)).where(
                PlateRead.tenant_id == user.tenant_id,
                PlateRead.created_at >= today_start,
                PlateRead.plate_text.in_(voi_plates),
            )
        )
        voi_match_count = voi_match_result.scalar() or 0

    return PlateStatsResponse(
        total_reads_today=today_count.scalar() or 0,
        unique_plates_today=unique_today.scalar() or 0,
        total_reads_week=week_count.scalar() or 0,
        voi_matches_today=voi_match_count,
    )


# --- Vehicles of Interest ---

@router.post("/voi", response_model=VOIResponse, status_code=status.HTTP_201_CREATED)
async def create_voi(
    body: VOICreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)

    voi = VehicleOfInterest(
        tenant_id=user.tenant_id,
        plate_text=body.plate_text.upper().strip(),
        label=body.label,
        alert_on_sight=body.alert_on_sight,
        notes=body.notes,
    )
    session.add(voi)
    await session.commit()
    await session.refresh(voi)
    return _voi_to_response(voi)


@router.get("/voi", response_model=list[VOIResponse])
async def list_voi(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(VehicleOfInterest)
        .where(VehicleOfInterest.tenant_id == user.tenant_id)
        .order_by(VehicleOfInterest.id.asc())
        .limit(limit)
        .offset(offset)
    )
    return [_voi_to_response(v) for v in result.scalars().all()]


@router.delete("/voi/{voi_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_voi(
    voi_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    result = await session.execute(
        select(VehicleOfInterest).where(
            VehicleOfInterest.id == voi_id,
            VehicleOfInterest.tenant_id == user.tenant_id,
        )
    )
    voi = result.scalar_one_or_none()
    if voi is None:
        raise HTTPException(status_code=404, detail="Vehicle of interest not found")
    await session.delete(voi)
    await session.commit()


def _voi_to_response(voi: VehicleOfInterest) -> dict:
    return {
        "id": voi.id,
        "plate_text": voi.plate_text,
        "label": voi.label,
        "alert_on_sight": voi.alert_on_sight,
        "notes": voi.notes,
        "created_at": voi.created_at.isoformat() if voi.created_at else "",
    }
