"""Camera profile CRUD endpoints — create, list, update, delete, activate."""

from __future__ import annotations

import logging

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.capabilities import profile_availability, profile_is_supported
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.patterns.policy import PATTERN_ZONE_TYPES
from sentinel.profiles.templates import PROFILE_PRESENTATION, PROFILE_TEMPLATES
from sentinel.utils.json_data import validate_json_data

logger = logging.getLogger("sentinel.api.profiles")

router = APIRouter(tags=["profiles"])

MAX_PROFILES_PER_CAMERA = 10
MAX_PATTERN_ZONES_PER_PROFILE = 50


async def _publish_zone_reload(camera_id: int) -> None:
    client = redis_async.from_url(load_config().redis.url)
    try:
        await client.publish(f"sentinel:zone-reload:{camera_id}", "reload")
    except Exception:
        logger.warning("Failed to publish zone-reload for camera %s", camera_id)
    finally:
        await client.aclose()


# --- Schemas ---

class ProfileCreate(BaseModel):
    template: str = Field(min_length=1, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_values(self):
        if self.name is not None:
            self.name = self.name.strip()
            if not self.name:
                raise ValueError("name must not be blank")
        return self


class ProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    config: dict | None = None

    @model_validator(mode="after")
    def validate_values(self):
        if self.name is not None:
            self.name = self.name.strip()
            if not self.name:
                raise ValueError("name must not be blank")
        if self.config is not None:
            validate_json_data(self.config)
        return self


class ProfileZoneReplacement(BaseModel):
    id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=128)
    zone_type: str = Field(min_length=1, max_length=50)
    polygon: list[list[float]]
    config: dict | None = None
    is_enabled: bool = True

    @model_validator(mode="after")
    def validate_values(self):
        from sentinel.api.zones import (
            _ZONE_NAME_RE,
            _validate_pattern_zone_config,
            _validate_polygon,
        )

        self.name = self.name.strip()
        if not self.name or not _ZONE_NAME_RE.fullmatch(self.name):
            raise ValueError("Invalid zone name")
        _validate_polygon(self.polygon, self.zone_type)
        if self.zone_type in PATTERN_ZONE_TYPES:
            self.config = _validate_pattern_zone_config(self.zone_type, self.config)
        if self.config is not None:
            validate_json_data(self.config)
        return self


class ProfileApply(BaseModel):
    template: str = Field(min_length=1, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    zones: list[ProfileZoneReplacement] = Field(max_length=100)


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


class ProfileTemplateResponse(BaseModel):
    key: str
    name: str
    description: str
    icon: str
    color: str
    drawing_tool: str
    zone_types: list[str]
    min_zones: int
    max_zones: int
    instructions: str
    status: str
    enabled: bool
    required_capability: str | None
    requirement: str | None
    minimum_accelerator_memory_mb: int | None
    status_detail: str


@router.get(
    "/api/profile-templates",
    response_model=list[ProfileTemplateResponse],
)
async def list_profile_templates(
    user: User = Depends(get_current_user),
):
    """Return every template with truthful readiness and requirement state."""
    config = load_config()
    responses: list[ProfileTemplateResponse] = []
    for key, template in PROFILE_TEMPLATES.items():
        presentation = PROFILE_PRESENTATION.get(
            key, {"icon": "◫", "color": "#94a3b8"}
        )
        availability = profile_availability(config, key)
        responses.append(
            ProfileTemplateResponse(
                key=key,
                name=template.display_name,
                description=template.description,
                icon=presentation["icon"],
                color=presentation["color"],
                drawing_tool=template.drawing_tool,
                zone_types=list(template.zone_types),
                min_zones=template.min_zones,
                max_zones=template.max_zones,
                instructions=template.drawing_instructions,
                status=str(availability["status"]),
                enabled=bool(availability["enabled"]),
                required_capability=(
                    str(availability["required_capability"])
                    if availability["required_capability"] is not None
                    else None
                ),
                requirement=(
                    str(availability["requirement"])
                    if availability["requirement"] is not None
                    else None
                ),
                minimum_accelerator_memory_mb=(
                    int(availability["minimum_accelerator_memory_mb"])
                    if availability["minimum_accelerator_memory_mb"] is not None
                    else None
                ),
                status_detail=str(availability["detail"]),
            )
        )
    return responses


# --- Helpers ---

async def _get_tenant_camera(
    camera_id: int, tenant_id: int, session: AsyncSession
) -> Camera:
    """Return active camera if it belongs to the tenant, else raise 404."""
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


async def _get_profile_for_tenant(
    profile_id: int, tenant_id: int, session: AsyncSession
) -> CameraProfile:
    """Return profile if the owning active camera belongs to the tenant, else raise 404."""
    cam_result = await session.execute(
        select(Camera.id).where(
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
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
    "/api/cameras/{camera_id}/profiles/apply",
    response_model=ProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def apply_profile(
    camera_id: int,
    body: ProfileApply,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Create, configure, and activate one profile in a single transaction."""
    require_write_access(user)
    await _get_tenant_camera(camera_id, user.tenant_id, session)
    template = PROFILE_TEMPLATES.get(body.template)
    if template is None or not profile_is_supported(load_config(), body.template):
        raise HTTPException(status_code=400, detail="Invalid template")
    if not template.min_zones <= len(body.zones) <= template.max_zones:
        raise HTTPException(
            status_code=422,
            detail=(
                f"This profile requires {template.min_zones} to "
                f"{template.max_zones} zones"
            ),
        )
    if any(item.zone_type not in template.zone_types for item in body.zones):
        raise HTTPException(status_code=422, detail="Unsupported zone type")

    count_result = await session.execute(
        select(func.count())
        .select_from(CameraProfile)
        .where(CameraProfile.camera_id == camera_id)
    )
    if (count_result.scalar() or 0) >= MAX_PROFILES_PER_CAMERA:
        raise HTTPException(
            status_code=409,
            detail=f"Maximum of {MAX_PROFILES_PER_CAMERA} profiles per camera reached",
        )

    gated = await gate_coverage_change(
        session, user, "profile.apply",
        target={"camera_id": camera_id}, body=body, summary=f"Template {body.template}",
    )
    if gated is not None:
        return gated

    active_result = await session.execute(
        select(CameraProfile).where(
            CameraProfile.camera_id == camera_id,
            CameraProfile.is_active.is_(True),
        )
    )
    for active in active_result.scalars():
        active.is_active = False
    await session.flush()

    profile = CameraProfile(
        camera_id=camera_id,
        name=(body.name or template.display_name).strip(),
        template=body.template,
        config=template.default_config or None,
        is_active=True,
    )
    session.add(profile)
    await session.flush()
    session.add_all(
        Zone(
            camera_id=camera_id,
            profile_id=profile.id,
            name=item.name,
            zone_type=item.zone_type,
            polygon=item.polygon,
            config=item.config,
            is_enabled=item.is_enabled,
        )
        for item in body.zones
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Another profile change is in progress, please retry",
        )
    await session.refresh(profile)
    await _publish_zone_reload(camera_id)
    return await _profile_to_response(profile, session)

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
    if template is None or not profile_is_supported(load_config(), body.template):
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

    if body.config is not None:
        gated = await gate_coverage_change(
            session, user, "profile.update",
            target={"profile_id": profile_id}, body=body, summary=f"Profile {profile.name}",
        )
        if gated is not None:
            return gated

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
    if not profile_is_supported(load_config(), profile.template):
        raise HTTPException(
            status_code=409,
            detail="This profile requires a model capability that is not installed",
        )

    gated = await gate_coverage_change(
        session, user, "profile.activate",
        target={"profile_id": profile_id}, summary=f"Profile {profile.name}",
    )
    if gated is not None:
        return gated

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

    await _publish_zone_reload(profile.camera_id)

    return await _profile_to_response(profile, session)


@router.put(
    "/api/profiles/{profile_id}/zones",
    response_model=list[dict],
)
async def replace_profile_zones(
    profile_id: int,
    body: list[ProfileZoneReplacement],
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Atomically replace a profile's complete zone set.

    Zone editors use one transaction so a network failure cannot leave half of
    the prior layout deleted and half of the new layout saved.
    """
    require_write_access(user)
    profile = await _get_profile_for_tenant(profile_id, user.tenant_id, session)
    if not profile_is_supported(load_config(), profile.template):
        raise HTTPException(
            status_code=409,
            detail="This profile requires a model capability that is not installed",
        )
    template = PROFILE_TEMPLATES.get(profile.template)
    if template is None:
        raise HTTPException(status_code=409, detail="Profile template is unavailable")
    from sentinel.api.zones import (
        _validate_pattern_zone_config,
        enforce_cumulative_exclusion_area_for_polygons,
    )

    regular_items = [item for item in body if item.zone_type not in PATTERN_ZONE_TYPES]
    pattern_items = [item for item in body if item.zone_type in PATTERN_ZONE_TYPES]
    if not template.min_zones <= len(regular_items) <= template.max_zones:
        raise HTTPException(
            status_code=422,
            detail=(
                f"This profile requires {template.min_zones} to "
                f"{template.max_zones} zones"
            ),
        )
    if len(pattern_items) > MAX_PATTERN_ZONES_PER_PROFILE:
        raise HTTPException(
            status_code=422,
            detail=f"A profile supports at most {MAX_PATTERN_ZONES_PER_PROFILE} Early Warning zones",
        )
    seen_pattern_keys: set[tuple[str, str]] = set()
    normalized_pattern_configs: dict[int, dict] = {}
    for idx, item in enumerate(pattern_items):
        key = (item.zone_type, item.name)
        if key in seen_pattern_keys:
            raise HTTPException(
                status_code=422,
                detail=f"Duplicate {item.zone_type} zone name: {item.name}",
            )
        seen_pattern_keys.add(key)
        try:
            normalized_pattern_configs[idx] = _validate_pattern_zone_config(
                item.zone_type, item.config
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    invalid_types = sorted(
        {item.zone_type for item in body} - (set(template.zone_types) | PATTERN_ZONE_TYPES)
    )
    if invalid_types:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported zone type: {', '.join(invalid_types)}",
        )
    supplied_ids = [item.id for item in body if item.id is not None]
    if len(supplied_ids) != len(set(supplied_ids)):
        raise HTTPException(status_code=422, detail="Duplicate zone IDs")
    if supplied_ids:
        existing_result = await session.execute(
            select(Zone.id).where(
                Zone.profile_id == profile.id,
                Zone.id.in_(supplied_ids),
            )
        )
        if {row[0] for row in existing_result} != set(supplied_ids):
            raise HTTPException(status_code=404, detail="Zone not found")

    gated = await gate_coverage_change(
        session, user, "profile.replace_zones",
        target={"profile_id": profile_id}, body=body,
        summary=f"Profile {profile.name}: {len(body)} zones",
    )
    if gated is not None:
        return gated

    enabled_exclusion_polys = [
        item.polygon
        for item in pattern_items
        if item.zone_type == "pattern_exclusion" and item.is_enabled
    ]
    if enabled_exclusion_polys:
        await enforce_cumulative_exclusion_area_for_polygons(
            session,
            profile.camera_id,
            enabled_exclusion_polys,
            exclude_profile_id=profile.id,
        )

    if pattern_items:
        # Replace pattern zones atomically when supplied so repeated PUTs cannot
        # accumulate duplicate or unbounded exclusion zones on a profile.
        await session.execute(delete(Zone).where(Zone.profile_id == profile.id))
    else:
        await session.execute(
            delete(Zone).where(
                Zone.profile_id == profile.id,
                ~Zone.zone_type.in_(PATTERN_ZONE_TYPES),
            )
        )
    pattern_idx = 0
    replacements: list[Zone] = []
    for item in body:
        cfg = item.config
        if item.zone_type in PATTERN_ZONE_TYPES:
            cfg = normalized_pattern_configs[pattern_idx]
            pattern_idx += 1
        replacements.append(
            Zone(
                camera_id=profile.camera_id,
                profile_id=profile.id,
                name=item.name,
                zone_type=item.zone_type,
                polygon=item.polygon,
                config=cfg,
                is_enabled=item.is_enabled,
            )
        )
    session.add_all(replacements)
    await session.commit()
    for zone in replacements:
        await session.refresh(zone)
    await _publish_zone_reload(profile.camera_id)
    return [
        {
            "id": zone.id,
            "camera_id": zone.camera_id,
            "profile_id": zone.profile_id,
            "name": zone.name,
            "zone_type": zone.zone_type,
            "polygon": zone.polygon,
            "config": zone.config,
            "is_enabled": zone.is_enabled,
        }
        for zone in replacements
    ]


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

    gated = await gate_coverage_change(
        session, user, "profile.delete",
        target={"profile_id": profile_id}, summary=f"Profile {profile.name}",
    )
    if gated is not None:
        return gated

    await session.delete(profile)
    await session.commit()
