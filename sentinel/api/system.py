"""System health, status, and admin endpoints."""

from __future__ import annotations

from typing import Literal
import json
import asyncio
import io
import logging
import os
import platform as platform_lib
import re
import shutil
import subprocess
import time
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
import psutil
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
import redis.asyncio as redis_async

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_platform_admin,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.capabilities import capability_manifest, model_is_provisioned
from sentinel.startup_validation import validate_startup_config
from sentinel.inference.gpu import STATUS_KEY as INFERENCE_STATUS_KEY
from sentinel.inference.gpu import read_status as read_inference_status
from sentinel.inference.recommendation import (
    DETECTOR_CATALOG,
    probe_hardware,
    recommend_detector,
)
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.utils.audit import log_audit
from sentinel.utils.config_file import update_config_file

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/capabilities")
async def get_capabilities(
    request: Request,
    user: User = Depends(get_current_user),
):
    """Return only features backed by the installed runtime/model contract."""
    config = load_config()
    manifest = capability_manifest(config)
    report = getattr(request.app.state, "startup_validation", None)
    if report is None:
        report = validate_startup_config(config, role="api")
    manifest["startup_validation"] = report.summary_dict()
    return manifest


# ---------------------------------------------------------------------------
# Hardware identity — requires auth
# ---------------------------------------------------------------------------

class SystemInfoResponse(BaseModel):
    version: str
    hardware_profile: str
    cpu: str
    gpu: str | None
    memory_gb: int
    operating_system: str
    architecture: str = ""
    gpu_memory_mb: int | None = None
    device_model: str | None = None


def _clean_hardware_name(value: str) -> str:
    value = value.replace("(R)", "").replace("(TM)", "")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" ,")


def _get_cpu_name() -> str:
    if os.name == "nt":
        try:
            import winreg

            key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if value:
                    return _clean_hardware_name(str(value))
        except OSError:
            pass

    try:
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.exists():
            for line in cpuinfo.read_text(errors="ignore").splitlines():
                if line.lower().startswith(("model name", "hardware")):
                    return _clean_hardware_name(line.split(":", 1)[1])
    except (OSError, IndexError):
        pass

    fallback = platform_lib.processor() or platform_lib.machine()
    return _clean_hardware_name(fallback) or "Unknown CPU"


def _get_gpu_name() -> str | None:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        names = [
            _clean_hardware_name(line)
            for line in result.stdout.splitlines()
            if line.strip()
        ]
        if names:
            return " + ".join(dict.fromkeys(names))
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _get_device_model() -> str | None:
    for candidate in (
        Path("/proc/device-tree/model"),
        Path("/sys/firmware/devicetree/base/model"),
    ):
        try:
            if candidate.exists():
                model = candidate.read_text(errors="ignore").replace("\x00", "").strip()
                if model:
                    return _clean_hardware_name(model)
        except OSError:
            pass

    tegra_release = Path("/etc/nv_tegra_release")
    try:
        if tegra_release.exists():
            return "NVIDIA Jetson (Tegra)"
    except OSError:
        pass
    return None


def _installed_memory_gb(total_bytes: int) -> int:
    """Normalize usable memory to the nearest standard installed capacity."""
    usable_gb = total_bytes / (1024 ** 3)
    standard_sizes = (2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)
    nearest = min(standard_sizes, key=lambda size: abs(size - usable_gb))
    if abs(nearest - usable_gb) <= max(1, nearest * 0.1):
        return nearest
    return max(1, round(usable_gb))


@lru_cache(maxsize=1)
def collect_hardware_info() -> dict[str, str | int | None]:
    """Collect a concise, user-facing summary of the current machine."""
    cpu = _get_cpu_name()
    gpu = _get_gpu_name()
    device_model = _get_device_model()
    memory_gb = _installed_memory_gb(psutil.virtual_memory().total)
    snapshot = probe_hardware()

    if device_model and "jetson" in device_model.lower():
        profile = device_model
        if f"{memory_gb}gb" not in profile.lower().replace(" ", ""):
            profile = f"{profile} · {memory_gb} GB RAM"
    else:
        profile_parts = [cpu]
        if gpu:
            profile_parts.append(gpu)
        profile_parts.append(f"{memory_gb} GB RAM")
        profile = " · ".join(profile_parts)

    return {
        "hardware_profile": profile,
        "cpu": cpu,
        "gpu": gpu,
        "memory_gb": memory_gb,
        "operating_system": f"{platform_lib.system()} {platform_lib.release()}",
        "architecture": platform_lib.machine().lower(),
        "gpu_memory_mb": snapshot.gpu_memory_mb,
        "device_model": device_model,
    }


@router.get("/info", response_model=SystemInfoResponse)
async def get_system_info(
    request: Request,
    user: User = Depends(get_current_user),
):
    """Return the application version and actual host hardware profile."""
    hw = await asyncio.to_thread(collect_hardware_info)
    if not hw.get("gpu") or not hw.get("gpu_memory_mb"):
        try:
            config = load_config()
            r = redis_async.from_url(
                config.redis.url, socket_connect_timeout=0.5, socket_timeout=0.5
            )
            try:
                raw_status = await r.get("sentinel:inference:status")
            finally:
                await r.aclose()
            if raw_status:
                inf_status = json.loads(raw_status)
                inf_gpu = inf_status.get("gpu") if isinstance(inf_status, dict) else None
                if isinstance(inf_gpu, dict):
                    gpu_name = _clean_hardware_name(str(inf_gpu.get("name") or ""))
                    if gpu_name and not hw.get("gpu"):
                        hw["gpu"] = gpu_name
                        parts = [hw["cpu"], gpu_name, f"{hw['memory_gb']} GB RAM"]
                        hw["hardware_profile"] = " · ".join(p for p in parts if p)
                    mem_mb = int(inf_gpu.get("total_memory_mb") or 0)
                    if mem_mb > 0 and not hw.get("gpu_memory_mb"):
                        hw["gpu_memory_mb"] = mem_mb
        except Exception:
            pass
    return SystemInfoResponse(
        version=request.app.version,
        **hw,
    )


async def _tenant_camera_count(
    user: User,
    session: AsyncSession,
) -> int:
    result = await session.execute(
        select(func.count(Camera.id)).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
            Camera.is_enabled.is_(True),
        )
    )
    return int(result.scalar_one())


def _model_recommendation_payload(camera_count: int) -> dict:
    config = load_config()
    hardware = probe_hardware()
    recommendation = recommend_detector(hardware, camera_count)
    installed = {
        spec.name: model_is_provisioned(config, spec.name)
        for spec in DETECTOR_CATALOG
    }
    recommended_installed = installed[recommendation.detector.name]
    return {
        "hardware": {
            "architecture": hardware.architecture,
            "system_memory_gb": hardware.system_memory_gb,
            "gpu_name": hardware.gpu_name,
            "gpu_memory_mb": hardware.gpu_memory_mb,
            "device_model": hardware.device_model,
        },
        "current": {
            "model": config.inference.model_name,
            "precision": config.inference.precision,
            "input_size": config.inference.input_size,
            "resource_mode": config.inference.resource_mode,
            "provisioned": model_is_provisioned(config),
        },
        "recommendation": {
            **recommendation.as_public_dict(),
            "installed": recommended_installed,
            "active": (
                config.inference.model_name == recommendation.detector.name
                and config.inference.precision == recommendation.precision
                and config.inference.input_size == recommendation.input_size
                and config.inference.resource_mode == recommendation.resource_mode
            ),
        },
        "available_detectors": [
            {**spec.as_public_dict(), "installed": installed[spec.name]}
            for spec in DETECTOR_CATALOG
        ],
    }


@router.get("/model-recommendation")
async def get_model_recommendation(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Recommend the strongest conservative detector for local hardware."""
    require_platform_admin(user)
    return _model_recommendation_payload(
        await _tenant_camera_count(user, session)
    )


@router.post("/model-recommendation/apply")
async def apply_model_recommendation(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Provision and activate the pinned hardware recommendation."""
    require_write_access(user)
    require_platform_admin(user)
    camera_count = await _tenant_camera_count(user, session)
    hardware = probe_hardware()
    recommendation = recommend_detector(hardware, camera_count)
    spec = recommendation.detector
    config = load_config()

    from sentinel.inference.engine import ModelManager

    try:
        manager = ModelManager(config.storage.models_dir)
        await asyncio.to_thread(
            manager.download_model,
            spec.name,
            source=spec.download_url,
            download_url=spec.download_url,
            expected_sha256=spec.sha256,
            expected_size=spec.artifact_size_bytes,
        )
        await asyncio.to_thread(
            update_config_file,
            {
                "inference": {
                    "model_name": spec.name,
                    "precision": recommendation.precision,
                    "input_size": recommendation.input_size,
                    "resource_mode": recommendation.resource_mode,
                }
            },
        )
    except (OSError, RuntimeError, ValueError):
        logger.exception("Recommended model installation failed")
        raise HTTPException(
            status_code=502,
            detail="The verified recommended model could not be installed",
        )

    restart_requested = False
    client = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        await client.set(
            "sentinel:control:restart_inference",
            "1",
            ex=120,
        )
        restart_requested = True
    except Exception:
        logger.warning(
            "Model was installed but inference restart could not be requested"
        )
    finally:
        await client.aclose()

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="model.recommendation_apply",
        resource_type="model",
        resource_id=spec.name,
        details={
            "precision": recommendation.precision,
            "input_size": recommendation.input_size,
            "resource_mode": recommendation.resource_mode,
            "camera_count": camera_count,
        },
    )
    await session.commit()
    return {
        "status": "applied",
        "model": spec.name,
        "restart_requested": restart_requested,
        "recommendation": recommendation.as_public_dict(),
    }


class BuildEngineRequest(BaseModel):
    model_name: str = Field(
        default="yolo11s",
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_\-\.]+$",
    )
    precision: Literal["fp32", "fp16", "int8"] = "fp16"
    input_size: int = Field(default=640, ge=160, le=1280)
    batch_size: int = Field(default=1, ge=1, le=16)
    calibration_data: str | None = Field(default=None, max_length=512)
    workspace_mb: int = Field(default=2048, ge=64, le=4096)


def _confine_calibration_data(raw_path: str | None, models_dir: str) -> str | None:
    """Confine TensorRT calibration_data strictly inside ``models_dir`` (no traversal or symlinks)."""
    if raw_path is None:
        return None
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="Invalid calibration_data path")
    models_root = Path(models_dir).resolve()
    cand = Path(cleaned)
    full_cand = cand if cand.is_absolute() else (models_root / cand)
    if full_cand.is_symlink():
        raise HTTPException(
            status_code=400,
            detail="calibration_data must not be a symlink",
        )
    resolved = full_cand.resolve()
    if resolved != models_root and not resolved.is_relative_to(models_root):
        raise HTTPException(
            status_code=400,
            detail="calibration_data must reside inside models_dir",
        )
    return str(resolved)


@router.post("/models/build-engine")
async def build_tensorrt_engine(
    body: BuildEngineRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Queue asynchronous compilation of a TensorRT engine."""
    require_write_access(user)
    require_platform_admin(user)
    config = load_config()
    confined_calibration = _confine_calibration_data(
        body.calibration_data, config.storage.models_dir
    )

    from sentinel.inference.tensorrt_builder import TensorRTBuilder
    if shutil.which("trtexec") is None:
        raise HTTPException(
            status_code=503,
            detail="TensorRT compiler (trtexec) is not available on this node",
        )
    builder = TensorRTBuilder(config.storage.models_dir)
    job = builder.start_build(
        model_name=body.model_name,
        precision=body.precision,
        input_size=body.input_size,
        batch_size=body.batch_size,
        calibration_data=confined_calibration,
        workspace_mb=body.workspace_mb,
    )
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="model.build_engine",
        resource_type="model",
        resource_id=body.model_name,
        details={"precision": body.precision, "job_id": job.job_id},
    )
    await session.commit()
    from dataclasses import asdict
    return asdict(job)


@router.get("/models/build-status/{job_id}")
async def get_engine_build_status(
    job_id: str,
    user: User = Depends(get_current_user),
):
    """Get real-time build status and logs of a TensorRT compilation job."""
    require_owner_or_admin(user)
    config = load_config()
    from sentinel.inference.tensorrt_builder import TensorRTBuilder
    from dataclasses import asdict

    builder = TensorRTBuilder(config.storage.models_dir)
    job = builder.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Build job not found")
    return asdict(job)


@router.get("/models/engines")
async def list_tensorrt_engines(
    user: User = Depends(get_current_user),
):
    """List compiled TensorRT execution engines in the appliance storage."""
    require_owner_or_admin(user)
    config = load_config()
    from sentinel.inference.tensorrt_builder import TensorRTBuilder

    builder = TensorRTBuilder(config.storage.models_dir)
    return {"engines": builder.list_compiled_engines(), "jobs": builder.list_jobs()}


# ---------------------------------------------------------------------------
# Hardware health (watchdog data from Redis) — requires auth
# ---------------------------------------------------------------------------

class SystemHealthResponse(BaseModel):
    cpu_percent: float
    memory_percent: float
    memory_used_mb: int
    disk_percent: float
    disk_used_gb: float
    gpu_temp_c: float | None
    cpu_temp_c: float | None
    uptime_seconds: int
    safe_mode: bool


@router.get("/health", response_model=SystemHealthResponse)
async def get_system_health(
    user: User = Depends(get_current_user),
):
    """Get system health metrics from the watchdog.

    Reads the latest health snapshot published by the watchdog to Redis.
    """
    config = load_config()
    health_data = None
    try:
        r = redis_async.from_url(
            config.redis.url, socket_connect_timeout=0.5, socket_timeout=0.5
        )
        try:
            health_data = await r.get("sentinel:health")
        finally:
            await r.aclose()
    except Exception as exc:
        logger.warning("Redis unavailable for watchdog health lookup: %s", exc)

    if health_data is None:
        raise HTTPException(status_code=503, detail="Health data not available (watchdog may not be running)")

    try:
        data = json.loads(health_data)
        return SystemHealthResponse(**data)
    except (json.JSONDecodeError, TypeError, ValueError):
        logger.warning("Watchdog published an invalid health snapshot")
        raise HTTPException(status_code=503, detail="Health data is invalid")


# ---------------------------------------------------------------------------
# Service status — NO auth (used by monitoring systems, load balancers)
# ---------------------------------------------------------------------------

class ServiceStatusResponse(BaseModel):
    status: str  # "ok" or "degraded"
    version: str
    uptime_seconds: int
    redis: str  # "connected" or "disconnected"
    database: str  # "connected" or "disconnected"


@router.get("/status", response_model=ServiceStatusResponse)
async def get_service_status(
    request: Request,
):
    """Service-level status for monitoring and load balancers (no auth).

    Reports API connectivity to Redis and the database, uptime since
    the application started, and a summary of camera health.
    """
    config = load_config()
    version = request.app.version

    # Uptime — monotonic clock recorded at startup
    started_at = getattr(request.app.state, "started_at", None)
    uptime_seconds = int(time.monotonic() - started_at) if started_at is not None else 0

    redis_status = "connected"
    r = redis_async.from_url(
        config.redis.url, socket_connect_timeout=2, socket_timeout=2
    )
    try:
        await asyncio.wait_for(r.ping(), timeout=2)
    except Exception:
        redis_status = "disconnected"
    finally:
        await r.aclose()

    db_status = "connected"
    engine = getattr(request.app.state, "engine", None)
    try:
        if engine is None:
            raise RuntimeError("Database engine has not started")
        async with engine.connect() as connection:
            await asyncio.wait_for(
                connection.execute(text("SELECT 1")), timeout=2
            )
    except Exception:
        db_status = "disconnected"

    overall_status = "ok" if redis_status == "connected" and db_status == "connected" else "degraded"

    return ServiceStatusResponse(
        status=overall_status,
        version=version,
        uptime_seconds=uptime_seconds,
        redis=redis_status,
        database=db_status,
    )


# ---------------------------------------------------------------------------
# Dashboard stats — requires auth
# ---------------------------------------------------------------------------

class AlertStats(BaseModel):
    today: int
    this_week: int
    all_time: int


class IncidentStats(BaseModel):
    open: int
    closed: int


class StorageUsage(BaseModel):
    database_size_bytes: int
    clips_dir_size_bytes: int


class CameraStats(BaseModel):
    total: int
    online: int
    offline: int


class SystemStatsResponse(BaseModel):
    alerts: AlertStats
    incidents: IncidentStats
    storage: StorageUsage
    cameras: CameraStats


@router.get("/stats", response_model=SystemStatsResponse)
async def get_system_stats(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Dashboard statistics — alert counts, incident breakdown, storage, cameras.

    Requires authentication. Scoped to the current user's tenant.
    """
    tenant_id = user.tenant_id
    now = datetime.now(timezone.utc)
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_week = start_of_today - timedelta(days=start_of_today.weekday())

    # --- Alert counts ---
    alerts_today_result = await session.execute(
        select(func.count()).select_from(Alert)
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= start_of_today)
    )
    alerts_today = alerts_today_result.scalar_one()

    alerts_week_result = await session.execute(
        select(func.count()).select_from(Alert)
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= start_of_week)
    )
    alerts_week = alerts_week_result.scalar_one()

    alerts_all_result = await session.execute(
        select(func.count()).select_from(Alert)
        .where(Alert.tenant_id == tenant_id)
    )
    alerts_all = alerts_all_result.scalar_one()

    # --- Incident counts ---
    incidents_open_result = await session.execute(
        select(func.count()).select_from(Incident)
        .where(Incident.tenant_id == tenant_id, Incident.status != "closed")
    )
    incidents_open = incidents_open_result.scalar_one()

    incidents_closed_result = await session.execute(
        select(func.count()).select_from(Incident)
        .where(Incident.tenant_id == tenant_id, Incident.status == "closed")
    )
    incidents_closed = incidents_closed_result.scalar_one()

    # --- Storage usage ---
    config = load_config()

    def calculate_database_size() -> int:
        database_size = 0
        database_url = config.database.url
        if "sqlite" in database_url:
            database_path = database_url.split("///")[-1]
            if database_path and os.path.isfile(database_path):
                database_size = os.path.getsize(database_path)
        return database_size

    db_size = await asyncio.to_thread(calculate_database_size)
    clips_size_result = await session.execute(
        select(func.coalesce(func.sum(AlertClip.size_bytes), 0))
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.tenant_id == tenant_id,
            AlertClip.recording_status == "ready",
        )
    )
    clips_size = int(clips_size_result.scalar_one())

    # --- Camera counts ---
    cameras_total_result = await session.execute(
        select(func.count()).select_from(Camera)
        .where(Camera.tenant_id == tenant_id)
    )
    cameras_total = cameras_total_result.scalar_one()

    cameras_online_result = await session.execute(
        select(func.count()).select_from(Camera)
        .where(Camera.tenant_id == tenant_id, Camera.is_online.is_(True))
    )
    cameras_online = cameras_online_result.scalar_one()

    return SystemStatsResponse(
        alerts=AlertStats(
            today=alerts_today,
            this_week=alerts_week,
            all_time=alerts_all,
        ),
        incidents=IncidentStats(
            open=incidents_open,
            closed=incidents_closed,
        ),
        storage=StorageUsage(
            database_size_bytes=db_size,
            clips_dir_size_bytes=clips_size,
        ),
        cameras=CameraStats(
            total=cameras_total,
            online=cameras_online,
            offline=cameras_total - cameras_online,
        ),
    )


# ---------------------------------------------------------------------------
# Storage estimate — requires auth
# ---------------------------------------------------------------------------

class StorageEstimateResponse(BaseModel):
    disk_total_gb: float
    disk_used_gb: float
    disk_free_gb: float
    clips_used_gb: float
    daily_estimate_mb: float
    days_remaining: int
    alerts_per_day_assumed: int
    estimate_basis: str
    sample_days: int


@router.get("/storage", response_model=StorageEstimateResponse)
async def get_storage_estimate(
    alerts_per_day: int = Query(10, ge=1, le=100_000),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Estimate tenant runway from measured clip production when available."""
    config = load_config()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    usage_result = await session.execute(
        select(
            func.coalesce(func.sum(AlertClip.size_bytes), 0),
            func.min(AlertClip.created_at),
            func.count(AlertClip.id),
        )
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.tenant_id == user.tenant_id,
            AlertClip.recording_status == "ready",
            AlertClip.created_at >= cutoff,
        )
    )
    recent_bytes, oldest, clip_count = usage_result.one()
    total_result = await session.execute(
        select(func.coalesce(func.sum(AlertClip.size_bytes), 0))
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.tenant_id == user.tenant_id,
            AlertClip.recording_status == "ready",
        )
    )
    tenant_bytes = int(total_result.scalar_one())
    if oldest is not None:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        sample_days = max(1, min(30, (now - oldest).days + 1))
    else:
        sample_days = 0
    if clip_count and sample_days:
        daily_bytes = int(recent_bytes) / sample_days
        basis = "measured_30_day_window"
        effective_alerts = max(1, round(clip_count / sample_days))
    else:
        daily_bytes = alerts_per_day * 2 * 1024 * 1024
        basis = "configured_assumption"
        effective_alerts = alerts_per_day

    clips_root = Path(config.storage.clips_dir)
    probe_path = clips_root
    try:
        while not probe_path.exists() and probe_path != probe_path.parent:
            probe_path = probe_path.parent
        disk = await asyncio.to_thread(psutil.disk_usage, str(probe_path))
    except OSError as exc:
        raise HTTPException(
            status_code=503, detail="Storage volume is not accessible"
        ) from exc
    # Tenant quota is already returned in settings; obtain it without exposing
    # other tenant data through this operational endpoint.
    from sentinel.models.tenant import Tenant

    quota_result = await session.execute(
        select(Tenant.storage_quota_gb).where(Tenant.id == user.tenant_id)
    )
    quota_gb = quota_result.scalar_one_or_none() or 100
    quota_free = max(0, quota_gb * 1024 ** 3 - tenant_bytes)
    usable_free = min(disk.free, quota_free)
    days_remaining = (
        int(usable_free / daily_bytes) if daily_bytes > 0 else 999_999
    )
    return StorageEstimateResponse(
        disk_total_gb=round(disk.total / 1024 ** 3, 1),
        disk_used_gb=round(disk.used / 1024 ** 3, 1),
        disk_free_gb=round(disk.free / 1024 ** 3, 1),
        clips_used_gb=round(tenant_bytes / 1024 ** 3, 3),
        daily_estimate_mb=round(daily_bytes / 1024 ** 2, 1),
        days_remaining=max(0, days_remaining),
        alerts_per_day_assumed=effective_alerts,
        estimate_basis=basis,
        sample_days=sample_days,
    )


async def _continuity_snapshot(
    tenant_id: int,
    session: AsyncSession,
) -> dict:
    """Return queue health without exposing event payloads or destinations."""
    due_notifications = (
        await session.execute(
            select(func.count(AlertNotification.id))
            .join(Alert, Alert.id == AlertNotification.alert_id)
            .where(
                Alert.tenant_id == tenant_id,
                AlertNotification.delivery_status == "pending",
            )
        )
    ).scalar_one()
    due_webhooks = (
        await session.execute(
            select(func.count(WebhookDelivery.id)).where(
                WebhookDelivery.tenant_id == tenant_id,
                WebhookDelivery.delivery_status == "pending",
            )
        )
    ).scalar_one()
    failed_webhooks = (
        await session.execute(
            select(func.count(WebhookDelivery.id)).where(
                WebhookDelivery.tenant_id == tenant_id,
                WebhookDelivery.delivery_status == "failed",
            )
        )
    ).scalar_one()
    stream = {"pending": None, "dead_letter": None, "reachable": False}
    config = load_config()
    client = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
        decode_responses=True,
    )
    try:
        pending = await client.xpending("sentinel:alerts", "sentinel-alert-workers")
        stream = {
            "pending": int(pending.get("pending", 0)),
            "dead_letter": int(
                await client.xlen("sentinel:alerts:dead-letter")
            ),
            "reachable": True,
        }
    except Exception:
        pass
    finally:
        await client.aclose()
    return {
        "alert_stream": stream,
        "notifications_pending": int(due_notifications),
        "webhooks_pending": int(due_webhooks),
        "webhooks_failed": int(failed_webhooks),
        "data_loss_detected": bool(stream["dead_letter"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/continuity")
async def get_continuity(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Compact continuity ledger for offline/retry visibility."""
    return await _continuity_snapshot(user.tenant_id, session)


@router.get("/readiness")
async def get_readiness_center(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Actionable edge-appliance readiness, scoped to the current tenant."""
    config = load_config()
    startup_report = getattr(request.app.state, "startup_validation", None)
    if startup_report is None:
        startup_report = validate_startup_config(config, role="api")
    camera_result = await session.execute(
        select(Camera).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    cameras = camera_result.scalars().all()
    client = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    redis_ok = False
    online = 0
    inference_status = None
    faces_beat = None
    try:
        redis_ok = bool(await client.ping())
        inference_status = read_inference_status(await client.get(INFERENCE_STATUS_KEY))
        from sentinel.faces.service import HEARTBEAT_KEY, read_heartbeat

        faces_beat = read_heartbeat(await client.get(HEARTBEAT_KEY))
        if cameras:
            values = await client.mget(
                [f"sentinel:heartbeat:{camera.id}" for camera in cameras]
            )
            online = sum(value is not None for value in values)
    except Exception:
        pass
    finally:
        await client.aclose()

    manifest = capability_manifest(config)
    root = Path(config.storage.clips_dir).resolve()
    probe_path = root
    while not probe_path.exists() and probe_path != probe_path.parent:
        probe_path = probe_path.parent
    disk = await asyncio.to_thread(psutil.disk_usage, str(probe_path))
    from sentinel.maintenance import pending_vacuum
    from sentinel.utils.camera_source import inspect_camera_credential_protection

    vacuum_pending = await pending_vacuum(session.bind) if session.bind is not None else False
    cred_status = await inspect_camera_credential_protection(session)
    cred_ready = bool(cred_status["ready"])
    unresolved_cam_count = int(cred_status["unresolved_camera_count"])
    if cred_ready:
        cred_detail = "All stored RTSP camera credentials verified encrypted"
    elif unresolved_cam_count > 0:
        cred_detail = f"{unresolved_cam_count} camera(s) have unprotected RTSP credentials"
    else:
        cred_detail = "Unresolved camera credential migration checkpoint requires verification"
    checks = [
        {
            "key": "database",
            "ready": True,
            "detail": (
                "Database query completed · pending vacuum (post-upgrade maintenance runs automatically)"
                if vacuum_pending
                else "Database query completed"
            ),
            "action": None,
        },
        {
            "key": "camera_credentials",
            "ready": cred_ready,
            "detail": cred_detail,
            "action": (
                None
                if cred_ready
                else "Run `sentinelctl cameras verify-credentials --repair` to encrypt unresolved camera credentials"
            ),
        },
        {
            "key": "redis",
            "ready": redis_ok,
            "detail": "Connected" if redis_ok else "Unavailable",
            "action": None if redis_ok else "Start or reconnect Redis",
        },
        {
            "key": "model",
            "ready": manifest["model_ready"],
            "detail": (
                f"{manifest['model']} ({manifest['precision']})"
                if manifest["model_ready"]
                else "Verified model artifact is missing"
            ),
            "action": (
                None
                if manifest["model_ready"]
                else "Run scripts/download_models.py"
            ),
        },
        _gpu_check(inference_status),
        _faces_check(faces_beat, config.faces.enabled),
        {
            "key": "cameras",
            "ready": bool(cameras) and online == len(cameras),
            "detail": f"{online} of {len(cameras)} online",
            "action": (
                None
                if cameras and online == len(cameras)
                else "Open Cameras and run commissioning"
            ),
        },
        {
            "key": "storage",
            "ready": disk.percent < 90,
            "detail": f"{100 - disk.percent:.1f}% free",
            "action": (
                None
                if disk.percent < 90
                else "Export or remove old evidence"
            ),
        },
        {
            "key": "startup_validation",
            "ready": startup_report.ok,
            "detail": (
                f"Passed ({len(startup_report.warnings)} warnings)"
                if startup_report.ok
                else f"{len(startup_report.errors)} fatal startup configuration error(s)"
            ),
            "action": (
                None
                if startup_report.ok
                else "Resolve fatal findings in startup_validation before accepting traffic"
            ),
        },
    ]
    return {
        "ready": all(check["ready"] for check in checks),
        "architecture": platform_lib.machine().lower(),
        "resource_mode": config.inference.resource_mode,
        "credential_protection": cred_status["status"],
        "checks": checks,
        "startup_validation": startup_report.summary_dict(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _faces_check(beat: dict | None, enabled: bool) -> dict:
    """Face recognition is a front-line feature: its GPU service must report in."""
    if not enabled:
        return {
            "key": "faces",
            "ready": True,
            "detail": "Face recognition is switched off (faces.enabled=false)",
            "action": None,
        }
    if beat and beat.get("state") == "ready":
        return {"key": "faces", "ready": True, "detail": "Faces service running on the GPU", "action": None}
    return {
        "key": "faces",
        "ready": False,
        "detail": "Faces service is not reporting",
        "action": "Start the faces service on a host with an NVIDIA GPU and provision face models",
    }


def _gpu_check(status: dict | None) -> dict:
    """Inference only ever runs on a GPU; surface whether it has one."""
    if status and status.get("state") == "running" and status.get("gpu"):
        gpu = status["gpu"]
        return {
            "key": "gpu",
            "ready": True,
            "detail": f"{gpu['name']} (CUDA {gpu.get('cuda_version') or '?'})",
            "action": None,
        }
    if status and status.get("state") == "gpu_unavailable":
        return {
            "key": "gpu",
            "ready": False,
            "detail": status.get("reason") or "No usable GPU",
            "action": "Inference is stopped. Install an NVIDIA GPU with drivers and the NVIDIA container runtime.",
        }
    return {
        "key": "gpu",
        "ready": False,
        "detail": "Inference service is not reporting",
        "action": "Start the inference service on a host with an NVIDIA GPU",
    }


@router.get("/outbound-map")
async def get_outbound_map(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Show what may leave the appliance without revealing credentials."""
    result = await session.execute(
        select(Webhook).where(Webhook.tenant_id == user.tenant_id)
    )
    webhooks = [
        {
            "kind": "webhook",
            "destination_host": urlsplit(webhook.url).hostname,
            "enabled": webhook.active,
            "events": webhook.events or [],
        }
        for webhook in result.scalars()
    ]
    preferences = user.notification_prefs or {}
    channels = [
        {
            "kind": "notification",
            "channel": name,
            "enabled": isinstance(value, dict) and bool(value.get("enabled")),
        }
        for name, value in preferences.items()
        if name in {"email", "telegram", "sms", "whatsapp", "slack"}
    ]
    remote = load_config().remote
    remote_host = (
        urlsplit(remote.admin_url).hostname if remote.admin_url else None
    )
    return {
        "local_processing": True,
        "destinations": webhooks
        + channels
        + (
            [{
                "kind": "remote_management",
                "destination_host": remote_host,
                "enabled": True,
            }]
            if remote_host
            else []
        ),
    }


@router.get("/commissioning-report")
async def get_commissioning_report(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Download a concise, customer-safe handoff report."""
    readiness = await get_readiness_center(request, user, session)
    continuity = await _continuity_snapshot(user.tenant_id, session)
    payload = {
        "product": "Sentinel by Horizon",
        "version": __import__("sentinel.version", fromlist=["__version__"]).__version__,
        "hardware": collect_hardware_info(),
        "readiness": readiness,
        "continuity": continuity,
    }
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": (
                'attachment; filename="sentinel-commissioning-report.json"'
            )
        },
    )


@router.get("/support-bundle")
async def get_support_bundle(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Return a small sanitized diagnostic bundle with no secrets or footage."""
    readiness = await get_readiness_center(request, user, session)
    continuity = await _continuity_snapshot(user.tenant_id, session)
    outbound = await get_outbound_map(user, session)
    config = load_config()
    safe_config = {
        "environment": config.environment,
        "architecture": platform_lib.machine().lower(),
        "inference": {
            "model": config.inference.model_name,
            "precision": config.inference.precision,
            "input_size": config.inference.input_size,
            "resource_mode": config.inference.resource_mode,
        },
        "storage": {"retention_days": config.storage.retention_days},
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        for name, value in {
            "readiness.json": readiness,
            "continuity.json": continuity,
            "outbound-map.json": outbound,
            "safe-config.json": safe_config,
            "hardware.json": collect_hardware_info(),
        }.items():
            archive.writestr(
                name,
                json.dumps(value, indent=2, default=str) + "\n",
            )
    buffer.seek(0)
    from fastapi.responses import StreamingResponse

    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                'attachment; filename="sentinel-support-bundle.zip"'
            ),
            "Cache-Control": "private, no-store",
        },
    )


# ---------------------------------------------------------------------------
# License info — requires auth
# ---------------------------------------------------------------------------

class LicenseResponse(BaseModel):
    valid: bool
    customer_name: str
    device_id: str
    expiry_date: str
    max_cameras: int
    features: list[str]
    days_until_expiry: int
    expired: bool
    in_grace_period: bool
    notifications_enabled: bool
    message: str


@router.get("/license", response_model=LicenseResponse)
async def get_license_info(
    user: User = Depends(get_current_user),
):
    """Get license status and device info."""
    from sentinel.license import validate_license

    info = validate_license()
    return LicenseResponse(
        valid=info.valid,
        customer_name=info.customer_name,
        device_id=info.device_id,
        expiry_date=info.expiry_date,
        max_cameras=info.max_cameras,
        features=info.features,
        days_until_expiry=info.days_until_expiry,
        expired=info.expired,
        in_grace_period=info.in_grace_period,
        notifications_enabled=info.notifications_enabled,
        message=info.message,
    )


from sentinel.api.gpu_runtime import router as _gpu_runtime_router  # noqa: E402
from sentinel.api.jobs import router as _jobs_router  # noqa: E402

router.include_router(_gpu_runtime_router)
router.include_router(_jobs_router)
