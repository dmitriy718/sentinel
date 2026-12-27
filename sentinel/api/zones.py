"""Zone CRUD endpoints — create, list, update, delete polygon zones."""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.actions import HANDLERS, _coverage
from sentinel.footage.coverage import COVERAGE_OPS, CoverageOp, gate_coverage_change
from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.api.profiles import _publish_zone_reload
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
from sentinel.utils.audit import log_audit
from sentinel.utils.json_data import validate_json_data
from sentinel.utils.tenant_scope import assert_tenant_match, tenant_select

COVERAGE_OPS.setdefault(
    "zone.create",
    CoverageOp(
        "sentinel.api.zones",
        "create_zone",
        "ZoneCreate",
        response_model="ZoneResponse",
        success_status=201,
    ),
)
HANDLERS.setdefault("zone.create", _coverage)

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
_EXCLUSION_GRID_N = 200


def _segments_intersect(
    a1: list[float], a2: list[float], b1: list[float], b2: list[float]
) -> bool:
    """Return True if closed segments [a1, a2] and [b1, b2] intersect."""
    ax1, ay1 = float(a1[0]), float(a1[1])
    ax2, ay2 = float(a2[0]), float(a2[1])
    bx1, by1 = float(b1[0]), float(b1[1])
    bx2, by2 = float(b2[0]), float(b2[1])
    if max(ax1, ax2) < min(bx1, bx2) or max(bx1, bx2) < min(ax1, ax2):
        return False
    if max(ay1, ay2) < min(by1, by2) or max(by1, by2) < min(ay1, ay2):
        return False

    def _orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    def _on_seg(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> bool:
        return min(px, rx) - 1e-12 <= qx <= max(px, rx) + 1e-12 and min(py, ry) - 1e-12 <= qy <= max(py, ry) + 1e-12

    o1 = _orient(ax1, ay1, ax2, ay2, bx1, by1)
    o2 = _orient(ax1, ay1, ax2, ay2, bx2, by2)
    o3 = _orient(bx1, by1, bx2, by2, ax1, ay1)
    o4 = _orient(bx1, by1, bx2, by2, ax2, ay2)
    eps = 1e-12
    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and _on_seg(ax1, ay1, bx1, by1, ax2, ay2):
        return True
    if abs(o2) <= eps and _on_seg(ax1, ay1, bx2, by2, ax2, ay2):
        return True
    if abs(o3) <= eps and _on_seg(bx1, by1, ax1, ay1, bx2, by2):
        return True
    if abs(o4) <= eps and _on_seg(bx1, by1, ax2, ay2, bx2, by2):
        return True
    return False


def _has_self_intersection(polygon: list[list[float]]) -> bool:
    n = len(polygon)
    if n < 4:
        return False
    for i in range(n):
        a1, a2 = polygon[i], polygon[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue  # Adjacent closing edges share vertex 0
            if _segments_intersect(a1, a2, polygon[j], polygon[(j + 1) % n]):
                return True
    return False


def _point_in_polygon(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if (yi > y) != (yj > y):
            x_inter = (xj - xi) * (y - yi) / ((yj - yi) or 1e-18) + xi
            if x < x_inter:
                inside = not inside
        j = i
    return inside


def _polygon_union_area(polygons: list[list[list[float]]], grid_n: int = _EXCLUSION_GRID_N) -> float:
    """Estimate exact 2D union area fraction over a deterministic ``grid_n x grid_n`` grid."""
    valid_polys = [p for p in polygons if len(p) >= 3]
    if not valid_polys:
        return 0.0
    prepared = [
        (
            p,
            min(float(pt[0]) for pt in p),
            max(float(pt[0]) for pt in p),
            min(float(pt[1]) for pt in p),
            max(float(pt[1]) for pt in p),
        )
        for p in valid_polys
    ]
    covered = 0
    inv_n = 1.0 / grid_n
    for gy in range(grid_n):
        cy = (gy + 0.5) * inv_n
        row_polys = [item for item in prepared if item[3] <= cy <= item[4]]
        if not row_polys:
            continue
        for gx in range(grid_n):
            cx = (gx + 0.5) * inv_n
            for poly, x0, x1, _y0, _y1 in row_polys:
                if x0 <= cx <= x1 and _point_in_polygon(cx, cy, poly):
                    covered += 1
                    break
    return covered / float(grid_n * grid_n)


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

    if zone_type != "entry_line" and _has_self_intersection(polygon):
        raise ValueError("polygon edges must not self-intersect")

    # Reject zones that cover too much of the frame (likely accidental).
    # Lines (entry_line) are exempt since they have no area.
    if zone_type != "entry_line":
        area = _polygon_area(polygon)
        too_large = (
            area >= _MAX_ZONE_AREA
            if zone_type == "pattern_exclusion"
            else area > _MAX_ZONE_AREA
        )
        if too_large:
            pct = int(area * 100)
            raise ValueError(
                f"Zone covers {pct}% of the frame which is too large "
                f"(maximum {int(_MAX_ZONE_AREA * 100)}%). "
                f"Draw a smaller zone over just the area you want to monitor."
            )


async def _lock_camera_row(session: AsyncSession, camera_id: int) -> None:
    """Serialize concurrent exclusion-zone mutations on non-SQLite databases."""
    bind = session.bind
    if bind is not None and bind.dialect.name != "sqlite":
        await session.execute(
            select(Camera.id).where(Camera.id == camera_id).with_for_update()
        )


async def enforce_cumulative_exclusion_area_for_polygons(
    session: AsyncSession,
    camera_id: int,
    new_polygons: list[list[list[float]]],
    *,
    exclude_zone_ids: set[int] | None = None,
    exclude_profile_id: int | None = None,
) -> None:
    """Ensure active pattern_exclusion zones on a camera stay strictly < 80% cumulative area."""
    if not new_polygons:
        return
    await _lock_camera_row(session, camera_id)
    query = select(Zone.polygon).where(
        Zone.camera_id == camera_id,
        Zone.zone_type == "pattern_exclusion",
        Zone.is_enabled.is_(True),
    )
    if exclude_zone_ids:
        query = query.where(~Zone.id.in_(exclude_zone_ids))
    if exclude_profile_id is not None:
        query = query.where(Zone.profile_id != exclude_profile_id)
    existing_polygons = (await session.execute(query)).scalars().all()
    all_polys = [poly for poly in existing_polygons if isinstance(poly, list)] + list(
        new_polygons
    )
    total_area = await asyncio.to_thread(_polygon_union_area, all_polys)
    if total_area >= _MAX_ZONE_AREA - 1e-9:
        raise HTTPException(
            status_code=422,
            detail=(
                "Cumulative pattern_exclusion zone area must remain strictly below "
                "80% of the camera frame"
            ),
        )


async def _enforce_cumulative_exclusion_area(
    session: AsyncSession,
    camera_id: int,
    new_polygon: list[list[float]],
    *,
    exclude_zone_id: int | None = None,
) -> None:
    """Ensure active pattern_exclusion zones on a camera stay strictly < 80% cumulative area."""
    await enforce_cumulative_exclusion_area_for_polygons(
        session,
        camera_id,
        [new_polygon],
        exclude_zone_ids={exclude_zone_id} if exclude_zone_id is not None else None,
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
    assert_tenant_match(camera, user.tenant_id, resource="camera")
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
    if body.zone_type not in PATTERN_ZONE_TYPES:
        count_result = await session.execute(
            select(func.count(Zone.id)).where(
                Zone.profile_id == profile.id,
                ~Zone.zone_type.in_(PATTERN_ZONE_TYPES),
            )
        )
        if (count_result.scalar() or 0) >= template.max_zones:
            raise HTTPException(
                status_code=409,
                detail=f"This profile supports at most {template.max_zones} zones",
            )

    if body.zone_type == "pattern_exclusion":
        if body.is_enabled:
            await _enforce_cumulative_exclusion_area(session, camera_id, body.polygon)
        gated = await gate_coverage_change(
            session,
            user,
            "zone.create",
            target={},
            body=body,
            summary=f"Exclusion zone {body.name} on camera {camera_id}",
        )
        if gated is not None:
            return gated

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
    await session.flush()
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="zone.create",
        resource_type="zone",
        resource_id=str(zone.id),
        details={
            "camera_id": camera_id,
            "profile_id": body.profile_id,
            "zone_type": body.zone_type,
            "name": body.name,
        },
    )
    await session.commit()
    await session.refresh(zone)
    await _publish_zone_reload(zone.camera_id)
    return zone


@router.get("", response_model=list[ZoneResponse])
async def list_zones(
    camera_id: int | None = None,
    profile_id: int | None = None,
    limit: int = Query(500, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    # Get non-deleted cameras for this tenant
    cam_result = await session.execute(
        tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None))
    )
    cam_ids = [cam.id for cam in cam_result.scalars().all()]
    if not cam_ids:
        return []

    query = select(Zone).where(Zone.camera_id.in_(cam_ids))
    if camera_id is not None:
        query = query.where(Zone.camera_id == camera_id)
    if profile_id is not None:
        query = query.where(Zone.profile_id == profile_id)
    query = query.order_by(Zone.id.asc()).limit(limit).offset(offset)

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
    # Verify zone belongs to user's tenant on a non-deleted camera
    cam_result = await session.execute(
        tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None))
    )
    cam_ids = [cam.id for cam in cam_result.scalars().all()]
    if not cam_ids:
        raise HTTPException(status_code=404, detail="Zone not found")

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

    will_be_enabled = (
        body.is_enabled if body.is_enabled is not None else zone.is_enabled
    )
    if (
        zone.zone_type == "pattern_exclusion"
        and will_be_enabled
        and (body.polygon is not None or body.is_enabled is True)
    ):
        await _enforce_cumulative_exclusion_area(
            session,
            zone.camera_id,
            body.polygon if body.polygon is not None else zone.polygon,
            exclude_zone_id=zone.id,
        )

    changed = body.model_dump(exclude_unset=True)
    # Note: enabling a pattern_exclusion zone REDUCES pattern coverage, so only
    # treat enabling as "broadens_only" for non-exclusion zones!
    broadens_only = (
        zone.zone_type != "pattern_exclusion"
        and set(changed) <= {"name", "is_enabled"}
        and changed.get("is_enabled", True)
    )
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

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="zone.update",
        resource_type="zone",
        resource_id=str(zone.id),
        details={"camera_id": zone.camera_id, "zone_type": zone.zone_type, "name": zone.name},
    )
    await session.commit()
    await session.refresh(zone)
    await _publish_zone_reload(zone.camera_id)
    return zone


@router.delete("/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_zone(
    zone_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    cam_result = await session.execute(
        tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None))
    )
    cam_ids = [cam.id for cam in cam_result.scalars().all()]
    if not cam_ids:
        raise HTTPException(status_code=404, detail="Zone not found")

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
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="zone.delete",
        resource_type="zone",
        resource_id=str(zone.id),
        details={"camera_id": zone.camera_id, "zone_type": zone.zone_type, "name": zone.name},
    )
    cam_id_deleted = zone.camera_id
    await session.delete(zone)
    await session.commit()
    await _publish_zone_reload(cam_id_deleted)
