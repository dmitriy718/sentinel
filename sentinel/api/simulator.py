"""Virtual Stream Simulator API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_write_access,
)
from sentinel.models.camera import Camera
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.user import User
from sentinel.services.stream_simulator import global_virtual_stream_simulator
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/simulator", tags=["simulator"])


async def _require_tenant_camera(
    db: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    cam_res = await db.execute(
        select(Camera).where(
            Camera.tenant_id == tenant_id,
            Camera.id == camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = cam_res.scalar_one_or_none()
    if camera is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )
    return camera


class StartSimulationRequest(BaseModel):
    camera_id: int
    scenario: str = Field(
        "perimeter_intrusion",
        pattern=r"^(perimeter_intrusion|parking_lot_alpr|warehouse_forklift|retail_traffic)$",
    )
    fps: int = Field(15, ge=1, le=60)
    width: int = Field(1280, ge=320, le=3840)
    height: int = Field(720, ge=240, le=2160)
    include_ground_truth_overlay: bool = False


class StopSimulationRequest(BaseModel):
    camera_id: int


@router.get("/scenarios", summary="List available simulation scenarios")
async def list_scenarios(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List out-of-the-box synthetic scenarios for demo and automated testing."""
    scenarios = global_virtual_stream_simulator.list_available_scenarios()
    return {
        "total_scenarios": len(scenarios),
        "scenarios": scenarios,
    }


@router.post("/start", summary="Start virtual camera stream simulation")
async def start_simulation(
    payload: StartSimulationRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Start synthetic video frame and ground-truth generation for a camera."""
    require_write_access(current_user)
    require_owner(current_user)

    # Verify camera exists and belongs to caller's tenant before starting stream
    camera = await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

    cfg_res = await db.execute(
        select(VirtualStreamConfig).where(
            VirtualStreamConfig.tenant_id == current_user.tenant_id,
            VirtualStreamConfig.camera_id == payload.camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if (
        camera.source_type in ("usb", "csi")
        or (
            cfg is None
            and camera.source_type != "simulator"
            and not str(camera.source_uri or "").startswith(("virtual://", "sim://"))
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Simulator cannot be attached to a real physical camera",
        )

    # Start memory simulator
    sim = global_virtual_stream_simulator.start_simulation(
        camera_id=payload.camera_id,
        scenario=payload.scenario,
        fps=payload.fps,
        width=payload.width,
        height=payload.height,
    )
    if not cfg:
        cfg = VirtualStreamConfig(
            tenant_id=current_user.tenant_id,
            camera_id=payload.camera_id,
            scenario=payload.scenario,
            fps=payload.fps,
            width=payload.width,
            height=payload.height,
            is_active=True,
            include_ground_truth_overlay=payload.include_ground_truth_overlay,
        )
        db.add(cfg)
    else:
        cfg.scenario = payload.scenario
        cfg.fps = payload.fps
        cfg.width = payload.width
        cfg.height = payload.height
        cfg.is_active = True
        cfg.include_ground_truth_overlay = payload.include_ground_truth_overlay

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="simulator.start",
        resource_type="camera",
        resource_id=str(payload.camera_id),
        details={"scenario": payload.scenario, "fps": payload.fps},
    )
    await db.commit()
    await db.refresh(cfg)

    return {
        "status": "running",
        "simulation": sim,
        "config": cfg.to_dict(),
    }


@router.post("/stop", summary="Stop virtual stream simulation")
async def stop_simulation(
    payload: StopSimulationRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Stop active simulation on a camera."""
    require_write_access(current_user)
    require_owner(current_user)

    # CRITICAL: verify camera ownership BEFORE stopping the stream!
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

    stopped = global_virtual_stream_simulator.stop_simulation(payload.camera_id)

    cfg_res = await db.execute(
        select(VirtualStreamConfig).where(
            VirtualStreamConfig.tenant_id == current_user.tenant_id,
            VirtualStreamConfig.camera_id == payload.camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if cfg:
        cfg.is_active = False

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="simulator.stop",
        resource_type="camera",
        resource_id=str(payload.camera_id),
        details={"stopped": stopped},
    )
    await db.commit()

    return {
        "camera_id": payload.camera_id,
        "stopped": stopped,
    }


@router.get("/frame/{camera_id}", summary="Get latest simulated frame metadata")
async def get_simulated_frame(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve simulated frame dimensions and ground truth bounding boxes."""
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)

    frame, annotations = global_virtual_stream_simulator.get_frame(camera_id)

    return {
        "camera_id": camera_id,
        "frame_shape": list(frame.shape),
        "ground_truth_annotations_count": len(annotations),
        "annotations": annotations,
    }
