"""ONVIF Zero-Config Discovery & PTZ Control API Router."""

from __future__ import annotations

import ipaddress
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services.onvif_discovery import (
    global_onvif_scanner,
    global_ptz_controller,
)
from sentinel.utils.audit import log_audit
from sentinel.utils.network import redact_url_credentials

router = APIRouter(prefix="/api/onvif", tags=["onvif"])


async def _require_tenant_camera(
    db: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    res = await db.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = res.scalar_one_or_none()
    if camera is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )
    return camera


class ScanRequest(BaseModel):
    target_subnet: str | None = Field(
        None, max_length=64, description="Optional target subnet (e.g. 192.168.1.0/24)"
    )
    timeout_seconds: float = Field(2.0, ge=0.5, le=10.0, description="Discovery listen timeout in seconds")

    @field_validator("target_subnet")
    @classmethod
    def validate_subnet(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        ipaddress.ip_network(cleaned, strict=False)
        return cleaned


class ProbeRequest(BaseModel):
    ip_address: str = Field(..., min_length=1, max_length=253, description="Camera IP address")
    port: int = Field(80, ge=1, le=65535, description="ONVIF port")
    username: str | None = Field(None, max_length=128, description="ONVIF username")
    password: str | None = Field(None, max_length=128, description="ONVIF password")

    @field_validator("ip_address")
    @classmethod
    def validate_ip_address(cls, value: str) -> str:
        cleaned = value.strip()
        ipaddress.ip_address(cleaned)
        return cleaned


class PTZMoveRequest(BaseModel):
    pan_speed: float = Field(0.0, ge=-1.0, le=1.0, description="Normalized horizontal pan speed (-1.0 left to 1.0 right)")
    tilt_speed: float = Field(0.0, ge=-1.0, le=1.0, description="Normalized vertical tilt speed (-1.0 down to 1.0 up)")
    zoom_speed: float = Field(0.0, ge=-1.0, le=1.0, description="Normalized zoom speed (-1.0 out to 1.0 in)")

    @field_validator("pan_speed", "tilt_speed", "zoom_speed")
    @classmethod
    def check_finite(cls, value: float) -> float:
        if not math.isfinite(float(value)):
            raise ValueError("PTZ speed values must be finite")
        return float(value)


@router.post("/discover", summary="Discover ONVIF cameras via WS-Discovery")
async def discover_cameras(
    payload: ScanRequest | None = None,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Execute WS-Discovery multicast scan to discover ONVIF Profile S/T cameras on the network."""
    require_write_access(current_user)
    timeout = payload.timeout_seconds if payload else 2.0
    subnet = payload.target_subnet if payload else None

    devices = await global_onvif_scanner.scan(timeout_seconds=timeout, target_subnet=subnet)
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="onvif.discover",
        resource_type="onvif",
        details={"target_subnet": subnet, "discovered": len(devices)},
    )
    await db.commit()
    return {
        "total_discovered": len(devices),
        "devices": [d.to_dict() for d in devices],
    }


@router.post("/probe", summary="Probe ONVIF device profiles and PTZ capabilities")
async def probe_device(
    payload: ProbeRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Probe an ONVIF camera to retrieve media streams, video encoders, and PTZ features."""
    require_write_access(current_user)
    auth_str = (
        f"{payload.username}:{payload.password}@"
        if payload.username and payload.password
        else (f"{payload.username}@" if payload.username else "")
    )
    rtsp_main = redact_url_credentials(
        f"rtsp://{auth_str}{payload.ip_address}:554/Streaming/Channels/101"
    )
    rtsp_sub = redact_url_credentials(
        f"rtsp://{auth_str}{payload.ip_address}:554/Streaming/Channels/102"
    )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="onvif.probe",
        resource_type="onvif",
        resource_id=f"{payload.ip_address}:{payload.port}",
        details={"ip_address": payload.ip_address, "port": payload.port},
    )
    await db.commit()

    return {
        "ip_address": payload.ip_address,
        "port": payload.port,
        "simulated": True,
        "probe_status": "synthetic_profile_preview",
        "onvif_version": "21.12 (Profile S/T/G)",
        "streams": {
            "main": {
                "name": "MainStream_HighRes",
                "rtsp_uri": rtsp_main,
                "encoding": "H264",
                "resolution": "3840x2160",
                "fps": 30,
            },
            "sub": {
                "name": "SubStream_LowRes",
                "rtsp_uri": rtsp_sub,
                "encoding": "H264",
                "resolution": "1280x720",
                "fps": 15,
            },
        },
        "ptz_capable": True,
        "ptz_capabilities": {
            "continuous_move": True,
            "absolute_move": True,
            "relative_move": True,
            "presets": True,
        },
    }


@router.post("/cameras/{camera_id}/ptz/move", summary="Issue continuous PTZ move command")
async def ptz_move(
    camera_id: int,
    payload: PTZMoveRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Move a PTZ camera continuously at specified velocity vector."""
    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)
    result = global_ptz_controller.continuous_move(
        camera_id=camera_id,
        pan_speed=payload.pan_speed,
        tilt_speed=payload.tilt_speed,
        zoom_speed=payload.zoom_speed,
    )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="onvif.ptz_move",
        resource_type="camera",
        resource_id=str(camera_id),
        details=payload.model_dump(),
    )
    await db.commit()
    return result


@router.post("/cameras/{camera_id}/ptz/stop", summary="Stop PTZ movement")
async def ptz_stop(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Halt all active PTZ pan/tilt/zoom motors on the camera."""
    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)
    result = global_ptz_controller.stop(camera_id=camera_id)
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="onvif.ptz_stop",
        resource_type="camera",
        resource_id=str(camera_id),
    )
    await db.commit()
    return result


@router.get("/cameras/{camera_id}/ptz/presets", summary="List PTZ presets")
async def get_ptz_presets(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve list of saved PTZ presets for a camera."""
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)
    presets = global_ptz_controller.get_presets(camera_id=camera_id)
    return {"camera_id": camera_id, "presets": presets}


@router.post("/cameras/{camera_id}/ptz/presets/{preset_id}/goto", summary="Navigate PTZ to preset")
async def goto_ptz_preset(
    camera_id: int,
    preset_id: int = Path(..., ge=1, le=1000),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Drive PTZ position directly to a configured preset."""
    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)
    try:
        result = global_ptz_controller.goto_preset(
            camera_id=camera_id, preset_id=preset_id
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="onvif.ptz_goto_preset",
        resource_type="camera",
        resource_id=str(camera_id),
        details={"preset_id": preset_id},
    )
    await db.commit()
    return result
