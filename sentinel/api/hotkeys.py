"""Hotkey API — bind keyboard shortcuts to camera profile activation."""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.user import User
from sentinel.utils.audit import log_audit

logger = logging.getLogger("sentinel.api.hotkeys")

router = APIRouter(prefix="/api/hotkeys", tags=["hotkeys"])

# Valid modifier keys and key names
_VALID_MODIFIERS = {"ctrl", "alt", "shift", "meta"}
_KEY_COMBO_RE = re.compile(
    r"^(ctrl|alt|shift|meta)(\+(ctrl|alt|shift|meta))*\+[a-z0-9]([a-z0-9]*|f[1-9]|f1[0-2])$"
)


# --- Schemas ---

class HotkeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    key_combo: str = Field(..., min_length=1, max_length=128)
    camera_id: int
    profile_id: int

    @field_validator("key_combo")
    @classmethod
    def validate_key_combo(cls, v: str) -> str:
        v = v.lower().strip()
        if not _KEY_COMBO_RE.match(v):
            raise ValueError(
                "key_combo must be modifier+key format "
                "(e.g., ctrl+f6, ctrl+shift+1, alt+l). "
                "Valid modifiers: ctrl, alt, shift, meta"
            )
        return v


class HotkeyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    key_combo: str | None = Field(default=None, min_length=1, max_length=128)
    is_enabled: bool | None = None

    @field_validator("key_combo")
    @classmethod
    def validate_key_combo(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.lower().strip()
            if not _KEY_COMBO_RE.match(v):
                raise ValueError("Invalid key_combo format")
        return v


class HotkeyResponse(BaseModel):
    id: int
    name: str
    key_combo: str
    camera_id: int
    profile_id: int
    is_enabled: bool
    created_at: str

    model_config = ConfigDict(from_attributes=True)


class HotkeyTriggerResponse(BaseModel):
    triggered: bool
    hotkey_name: str
    profile_id: int
    profile_name: str
    camera_id: int
    camera_name: str


# --- Endpoints ---

@router.post("", response_model=HotkeyResponse, status_code=status.HTTP_201_CREATED)
async def create_hotkey(
    body: HotkeyCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a new hotkey binding."""
    require_write_access(user)
    require_owner_or_admin(user)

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

    # Check for duplicate key_combo within tenant
    dup_result = await session.execute(
        select(HotkeyBinding).where(
            HotkeyBinding.tenant_id == user.tenant_id,
            HotkeyBinding.key_combo == body.key_combo,
            HotkeyBinding.is_enabled.is_(True),
        )
    )
    if dup_result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Key combo '{body.key_combo}' is already bound to another action",
        )

    hotkey = HotkeyBinding(
        tenant_id=user.tenant_id,
        name=body.name.strip(),
        key_combo=body.key_combo,
        camera_id=body.camera_id,
        profile_id=body.profile_id,
    )
    session.add(hotkey)
    await session.flush()
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="hotkey.create",
        resource_type="hotkey",
        resource_id=str(hotkey.id),
        details={
            "key_combo": hotkey.key_combo,
            "camera_id": hotkey.camera_id,
            "profile_id": hotkey.profile_id,
        },
    )
    await session.commit()
    await session.refresh(hotkey)
    return _to_response(hotkey)


@router.get("", response_model=list[HotkeyResponse])
async def list_hotkeys(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List all hotkey bindings for the current tenant."""
    result = await session.execute(
        select(HotkeyBinding)
        .where(HotkeyBinding.tenant_id == user.tenant_id)
        .order_by(HotkeyBinding.name)
    )
    return [_to_response(h) for h in result.scalars().all()]


@router.patch("/{hotkey_id}", response_model=HotkeyResponse)
async def update_hotkey(
    hotkey_id: int,
    body: HotkeyUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Update a hotkey binding."""
    require_write_access(user)
    require_owner_or_admin(user)
    hotkey = await _get_hotkey(hotkey_id, user.tenant_id, session)

    if body.name is not None:
        hotkey.name = body.name.strip()
    if body.key_combo is not None:
        # Check for duplicate
        dup_result = await session.execute(
            select(HotkeyBinding).where(
                HotkeyBinding.tenant_id == user.tenant_id,
                HotkeyBinding.key_combo == body.key_combo,
                HotkeyBinding.id != hotkey_id,
                HotkeyBinding.is_enabled.is_(True),
            )
        )
        if dup_result.scalar_one_or_none() is not None:
            raise HTTPException(status_code=409, detail=f"Key combo '{body.key_combo}' already in use")
        hotkey.key_combo = body.key_combo
    if body.is_enabled is not None:
        hotkey.is_enabled = body.is_enabled

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="hotkey.update",
        resource_type="hotkey",
        resource_id=str(hotkey.id),
        details={"key_combo": hotkey.key_combo, "is_enabled": hotkey.is_enabled},
    )
    await session.commit()
    await session.refresh(hotkey)
    return _to_response(hotkey)


@router.delete("/{hotkey_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_hotkey(
    hotkey_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Delete a hotkey binding."""
    require_write_access(user)
    require_owner_or_admin(user)
    hotkey = await _get_hotkey(hotkey_id, user.tenant_id, session)
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="hotkey.delete",
        resource_type="hotkey",
        resource_id=str(hotkey.id),
        details={"key_combo": hotkey.key_combo},
    )
    await session.delete(hotkey)
    await session.commit()


@router.post("/trigger/{key_combo}", response_model=HotkeyTriggerResponse)
async def trigger_hotkey(
    key_combo: str,
    expected_hotkey_id: int | None = None,
    expected_camera_id: int | None = None,
    expected_profile_id: int | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Trigger a hotkey — activates the bound camera profile.

    Called by the frontend when a keyboard shortcut is pressed.
    """
    require_write_access(user)
    key_combo = key_combo.lower().strip()
    if len(key_combo) > 128:
        raise HTTPException(status_code=422, detail="key_combo exceeds maximum length")

    result = await session.execute(
        select(HotkeyBinding).where(
            HotkeyBinding.tenant_id == user.tenant_id,
            HotkeyBinding.key_combo == key_combo,
            HotkeyBinding.is_enabled.is_(True),
        )
    )
    hotkey = result.scalar_one_or_none()
    if hotkey is None:
        raise HTTPException(status_code=404, detail="No hotkey binding found for this combo")

    if expected_hotkey_id is not None and hotkey.id != expected_hotkey_id:
        raise HTTPException(status_code=409, detail="Hotkey binding changed before trigger; reload and retry")
    if expected_camera_id is not None and hotkey.camera_id != expected_camera_id:
        raise HTTPException(status_code=409, detail="Hotkey camera target changed before trigger; reload and retry")
    if expected_profile_id is not None and hotkey.profile_id != expected_profile_id:
        raise HTTPException(status_code=409, detail="Hotkey profile target changed before trigger; reload and retry")

    # Fetch active camera and profile names for the response
    cam_result = await session.execute(
        select(Camera).where(
            Camera.id == hotkey.camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = cam_result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera no longer exists")

    prof_result = await session.execute(
        select(CameraProfile).where(
            CameraProfile.id == hotkey.profile_id,
            CameraProfile.camera_id == hotkey.camera_id,
        )
    )
    profile = prof_result.scalar_one_or_none()
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile no longer exists")
    from sentinel.capabilities import profile_is_supported

    config = load_config()
    if not profile_is_supported(config, profile.template):
        raise HTTPException(
            status_code=409,
            detail="This profile requires a model capability that is not installed",
        )

    # Switching profiles changes what the camera records: owner approval.
    if not profile.is_active:
        gated = await gate_coverage_change(
            session,
            user,
            "hotkey.trigger",
            target={
                "key_combo": key_combo,
                "expected_hotkey_id": hotkey.id,
                "expected_camera_id": camera.id,
                "expected_profile_id": profile.id,
            },
            summary=f"Hotkey {hotkey.name}: {profile.name}",
        )
        if gated is not None:
            return gated

    # Deactivate all profiles for this camera, activate the target
    await session.execute(
        update(CameraProfile)
        .where(
            CameraProfile.camera_id == hotkey.camera_id,
            CameraProfile.is_active.is_(True),
        )
        .values(is_active=False)
    )
    profile.is_active = True
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="hotkey.trigger",
        resource_type="hotkey",
        resource_id=str(hotkey.id),
        details={
            "key_combo": hotkey.key_combo,
            "camera_id": camera.id,
            "profile_id": profile.id,
        },
    )
    await session.commit()

    # Publish zone-reload signal
    try:
        import redis.asyncio as redis_async

        r = redis_async.from_url(
            config.redis.url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        try:
            await r.publish(f"sentinel:zone-reload:{hotkey.camera_id}", "reload")
        finally:
            await r.aclose()
    except Exception:
        logger.warning("Failed to publish zone-reload for camera %s", hotkey.camera_id)

    logger.info(
        "Hotkey triggered: '%s' -> profile '%s' on camera '%s'",
        hotkey.key_combo, profile.name, camera.name,
    )

    return HotkeyTriggerResponse(
        triggered=True,
        hotkey_name=hotkey.name,
        profile_id=profile.id,
        profile_name=profile.name,
        camera_id=camera.id,
        camera_name=camera.name,
    )


# --- Helpers ---

async def _get_hotkey(
    hotkey_id: int, tenant_id: int, session: AsyncSession
) -> HotkeyBinding:
    result = await session.execute(
        select(HotkeyBinding).where(
            HotkeyBinding.id == hotkey_id,
            HotkeyBinding.tenant_id == tenant_id,
        )
    )
    hotkey = result.scalar_one_or_none()
    if hotkey is None:
        raise HTTPException(status_code=404, detail="Hotkey binding not found")
    return hotkey


def _to_response(hotkey: HotkeyBinding) -> dict:
    return {
        "id": hotkey.id,
        "name": hotkey.name,
        "key_combo": hotkey.key_combo,
        "camera_id": hotkey.camera_id,
        "profile_id": hotkey.profile_id,
        "is_enabled": hotkey.is_enabled,
        "created_at": hotkey.created_at.isoformat() if hotkey.created_at else "",
    }
