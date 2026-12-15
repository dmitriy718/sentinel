"""Zone CRUD endpoints — create, list, update, delete polygon zones."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.constants import VALID_ZONE_TYPES
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.patterns.catalog import PATTERNS
from sentinel.patterns.policy import PATTERN_ZONE_TYPES
from sentinel.capabilities import profile_is_supported
from sentinel.config import load_config
from sentinel.profiles.templates import PROFILE_TEMPLATES
from sentinel.utils.json_data import validate_json_data

router = APIRouter(prefix="/api/zones", tags=["zones"])

# Zone name: alphanumeric, spaces, hyphens, underscores, periods only
_ZONE_NAME_RE = re.compile(r"^[a-zA-Z0-9 _\-\.]+$")

# Maximum number of polygon points (prevent abuse with huge polygons)
_MAX_POLYGON_POINTS = 100


def _polygon_area(polygon: list[list[float]]) -> float:
    """Calculate area of a polygon using the shoelace formula.

    Assumes normalized 0-1 coordinates, so area 1.0 = entire frame.
    """
    n = len(polygon)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        j = (i + 1) % n
        area += polygon[i][0] * polygon[j][1]
        area -= polygon[j][0] * polygon[i][1]
    return abs(area) / 2.0


# Maximum zone area as fraction of total frame (80%).
# Zones larger than this are almost certainly accidental (user drew a
# rectangle over the entire camera view instead of a specific area).
_MAX_ZONE_AREA = 0.80


def _validate_polygon(polygon: list[list[float]], zone_type: str) -> None:
    """Validate polygon geometry.

    - entry_line zones need at least 2 points (a line)
    - all other zone types need at least 3 points (a closed polygon)
    - all points must be normalized 0-1
    - maximum 100 points to prevent abuse
    - polygon must not cover more than 80% of the frame
    """
    min_points = 2 if zone_type == "entry_line" else 3
    if len(polygon) < min_points:
        raise ValueError(
            f"polygon must have at least {min_points} points for {zone_type} zones"
        )
    if len(polygon) > _MAX_POLYGON_POINTS:
        raise ValueError(f"polygon must not exceed {_MAX_POLYGON_POINTS} points")

    for i, point in enumerate(polygon):
        if len(point) != 2:
            raise ValueError(f"polygon point {i} must be [x, y]")
        x, y = point
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise ValueError(f"polygon point {i} coordinates must be numbers")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError("polygon coordinates must be normalized 0-1")

    # Check for duplicate consecutive points (degenerate geometry)
    for i in range(1, len(polygon)):
        if polygon[i] == polygon[i - 1]:
            raise ValueError(f"polygon has duplicate consecutive points at index {i}")

    # Reject zones that cover too much of the frame (likely accidental).
    # Lines (entry_line) are exempt since they have no area.
    if zone_type != "entry_line":
        area = _polygon_area(polygon)
        if area > _MAX_ZONE_AREA:
            pct = int(area * 100)
            raise ValueError(
                f"Zone covers {pct}% of the frame which is too large "
                f"(maximum {int(_MAX_ZONE_AREA * 100)}%). "
                f"Draw a smaller zone over just the area you want to monitor."
            )


def _validate_pattern_zone_config(zone_type: str, config: dict | None) -> dict:
    """Early Warning zones: ``{"patterns": [catalog keys]}`` or ``{"dwell_s": seconds}``."""
    config = dict(config or {})
    if zone_type == "pattern_exclusion":
        patterns = config.get("patterns") or []
        if not isinstance(patterns, list) or any(p not in PATTERNS for p in patterns):
            raise ValueError("pattern_exclusion zones need 'patterns': a list of Early Warning pattern keys")
        return {"patterns": sorted(set(patterns))}
    dwell_s = config.get("dwell_s", 300)
    if isinstance(dwell_s, bool) or not isinstance(dwell_s, (int, float)) or not 10 <= dwell_s <= 86400:
        raise ValueError("pattern_dwell zones need 'dwell_s' between 10 and 86400 seconds")
    return {"dwell_s": float(dwell_s)}


class ZoneCreate(BaseModel):
    profile_id: int
    camera_id: int | None = None
    name: str = Field(..., min_length=1, max_length=128)
    zone_type: str
    polygon: list[list[float]]
    config: dict | None = None
    is_enabled: bool = True

    @model_validator(mode="after")
    def validate_fields(self):
        # Validate zone name
        if not _ZONE_NAME_RE.match(self.name):
            raise ValueError(
                "Zone name may only contain letters, numbers, spaces, "
                "hyphens, underscores, and periods"
            )

        allowed_types = VALID_ZONE_TYPES | PATTERN_ZONE_TYPES
        if self.zone_type not in allowed_types:
            raise ValueError(f"zone_type must be one of: {', '.join(sorted(allowed_types))}")

        _validate_polygon(self.polygon, self.zone_type)
        if self.zone_type in PATTERN_ZONE_TYPES:
            self.config = _validate_pattern_zone_config(self.zone_type, self.config)
        if self.config is not None:
            validate_json_data(self.config)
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

    model_config = ConfigDict(from_attributes=True)


class ZoneUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    polygon: list[list[float]] | None = None
    config: dict | None = None
    is_enabled: bool | None = None

    @model_validator(mode="after")
    def validate_update_fields(self):
        if self.name is not None and not _ZONE_NAME_RE.match(self.name):
            raise ValueError(
                "Zone name may only contain letters, numbers, spaces, "
                "hyphens, underscores, and periods"
            )
        if self.polygon is not None:
            # Use entry_line minimum (2 points) since we don't know the zone_type here;
            # the more restrictive check is on create. For updates, require at least 2 points.
            if len(self.polygon) < 2:
                raise ValueError("polygon must have at least 2 points")
            if len(self.polygon) > _MAX_POLYGON_POINTS:
                raise ValueError(f"polygon must not exceed {_MAX_POLYGON_POINTS} points")
            for i, point in enumerate(self.polygon):
                if len(point) != 2:
                    raise ValueError(f"polygon point {i} must be [x, y]")
                x, y = point
                if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                    raise ValueError(f"polygon point {i} coordinates must be numbers")
                if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                    raise ValueError("polygon coordinates must be normalized 0-1")
            for i in range(1, len(self.polygon)):
                if self.polygon[i] == self.polygon[i - 1]:
                    raise ValueError(f"polygon has duplicate consecutive points at index {i}")
        if self.config is not None:
            validate_json_data(self.config)
        return self


@router.post("", response_model=ZoneResponse, status_code=status.HTTP_201_CREATED)
async def create_zone(
    body: ZoneCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)

    profile_result = await session.execute(
        select(CameraProfile, Camera)
        .join(Camera, Camera.id == CameraProfile.camera_id)
        .where(
            CameraProfile.id == body.profile_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    profile_row = profile_result.one_or_none()
    if profile_row is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile, camera = profile_row
    if body.camera_id is not None and body.camera_id != profile.camera_id:
        raise HTTPException(
            status_code=409,
            detail="Profile does not belong to the requested camera",
        )
    camera_id = camera.id
    template = PROFILE_TEMPLATES.get(profile.template)
    if (
        template is None
        or not profile_is_supported(load_config(), profile.template)
    ):
        raise HTTPException(
            status_code=409,
            detail="Profile template is not available on this installation",
        )
    # Early Warning zones (exclusion / dwell) work with every profile template.
    if body.zone_type not in template.zone_types and body.zone_type not in PATTERN_ZONE_TYPES:
        raise HTTPException(
            status_code=422,
            detail="Zone type is not allowed by this profile template",
        )
    count_result = await session.execute(
        select(func.count(Zone.id)).where(Zone.profile_id == profile.id)
    )
    if (count_result.scalar() or 0) >= template.max_zones:
        raise HTTPException(
            status_code=409,
            detail=f"This profile supports at most {template.max_zones} zones",
        )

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
    require_write_access(user)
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

    if body.polygon is not None:
        try:
            _validate_polygon(body.polygon, zone.zone_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    changed = body.model_dump(exclude_unset=True)
    broadens_only = set(changed) <= {"name", "is_enabled"} and changed.get("is_enabled", True)
    if not broadens_only:
        gated = await gate_coverage_change(
            session, user, "zone.update",
            target={"zone_id": zone_id}, body=body, summary=f"Zone {zone.name}",
        )
        if gated is not None:
            return gated

    if body.name is not None:
        zone.name = body.name
    if body.polygon is not None:
        try:
            _validate_polygon(body.polygon, zone.zone_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        zone.polygon = body.polygon
    if body.config is not None:
        if zone.zone_type in PATTERN_ZONE_TYPES:
            try:
                zone.config = _validate_pattern_zone_config(zone.zone_type, body.config)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        else:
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
    require_write_access(user)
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

    gated = await gate_coverage_change(
        session, user, "zone.delete", target={"zone_id": zone_id}, summary=f"Zone {zone.name}",
    )
    if gated is not None:
        return gated
    await session.delete(zone)
    await session.commit()
