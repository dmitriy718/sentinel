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
from sentinel.capabilities import (
    capability_manifest,
    face_models_provisioned,
    model_is_provisioned,
)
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
    disk_percent: float | None
    disk_used_gb: float | None
    gpu_temp_c: float | None
    cpu_temp_c: float | None
    uptime_seconds: int
    safe_mode: bool
    mount_missing: bool = False
    status: str = "ok"
    degraded_reasons: list[str] = Field(default_factory=list)
    service_states: dict[str, str] = Field(default_factory=dict)
    worker_crash_counts: dict[str, int] = Field(default_factory=dict)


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


_status_redis_clients: dict[tuple[str, int], redis_async.Redis] = {}


def _safe_url_hostname(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    try:
        return urlsplit(raw_url).hostname
    except ValueError:
        return None


def _get_status_redis(url: str) -> redis_async.Redis:
    key = (url, id(asyncio.get_running_loop()))
    client = _status_redis_clients.get(key)
    if client is None:
        if len(_status_redis_clients) > 16:
            _status_redis_clients.clear()
        client = redis_async.from_url(
            url, socket_connect_timeout=2, socket_timeout=2
        )
        _status_redis_clients[key] = client
    return client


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
    loop_key = (config.redis.url, id(asyncio.get_running_loop()))
    r = _get_status_redis(config.redis.url)
    try:
        await asyncio.wait_for(r.ping(), timeout=2)
    except Exception:
        redis_status = "disconnected"
        evicted = _status_redis_clients.pop(loop_key, None)
        target = evicted or r
        try:
            await target.aclose()
        except Exception:
            pass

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
        .where(Camera.tenant_id == tenant_id, Camera.deleted_at.is_(None))
    )
    cameras_total = cameras_total_result.scalar_one()

    cameras_online_result = await session.execute(
        select(func.count()).select_from(Camera)
        .where(
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
            Camera.is_online.is_(True),
        )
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


_INFERENCE_FRESHNESS_MAX_AGE_S = 120.0
_DEFAULT_CLIPS_DIR = "/mnt/sentinel-data/clips"
_DEFAULT_TRANSIENT_REDIS_URL = "redis://127.0.0.1:6380/0"


async def _probe_mediamtx_reachability(
    rtsp_url: str,
    *,
    timeout: float = 1.0,
) -> tuple[bool, str]:
    """Bounded TCP reachability probe for MediaMTX when WHEP is enabled."""
    try:
        parts = urlsplit(rtsp_url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False, "MediaMTX URL is invalid or missing a hostname"
    if not host:
        return False, "MediaMTX URL is invalid or missing a hostname"
    if port is None:
        port = 8554 if parts.scheme.lower() in {"rtsp", "rtsps"} else 8889
    writer = None
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )
        return True, f"MediaMTX reachable ({host}:{port})"
    except (asyncio.TimeoutError, OSError):
        return False, f"MediaMTX unreachable ({host}:{port})"
    finally:
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=0.2)
            except Exception:
                pass


def _probe_storage_mount(
    config,
    *,
    disk_ready_threshold: float = 95.0,
) -> dict:
    """Verify configured storage data_dir mount existence and disk utilization."""
    explicit_data_dir = getattr(config.storage, "data_dir", None)
    is_prod = str(getattr(config, "environment", "")).strip().lower() == "production"
    clips_dir = str(getattr(config.storage, "clips_dir", _DEFAULT_CLIPS_DIR))

    if explicit_data_dir:
        target_path = Path(str(explicit_data_dir))
        strict_mount = True
    else:
        target_path = Path(clips_dir).parent
        strict_mount = is_prod or (clips_dir != _DEFAULT_CLIPS_DIR)

    try:
        if strict_mount:
            if not target_path.exists():
                raise FileNotFoundError("Configured storage data_dir mount is missing")
            disk = psutil.disk_usage(str(target_path))
        else:
            probe_path = target_path
            while not probe_path.exists() and probe_path != probe_path.parent:
                probe_path = probe_path.parent
            if not probe_path.exists():
                raise FileNotFoundError("Storage volume path is missing")
            disk = psutil.disk_usage(str(probe_path))
    except (FileNotFoundError, OSError):
        return {
            "status": "critical",
            "ready": False,
            "mount_missing": True,
            "disk_percent": None,
            "free_percent": None,
            "degraded_reason": "storage_mount_missing",
            "detail": "Configured storage mount is missing or unreadable",
            "action": "Mount or repair the configured Sentinel storage volume",
        }

    disk_percent = round(float(disk.percent), 1)
    free_percent = round(max(0.0, 100.0 - float(disk.percent)), 1)
    if disk.percent >= 95.0:
        return {
            "status": "critical",
            "ready": False,
            "mount_missing": False,
            "disk_percent": disk_percent,
            "free_percent": free_percent,
            "degraded_reason": "storage_disk_critical",
            "detail": f"Disk critically full ({disk_percent:.1f}% used, {free_percent:.1f}% free)",
            "action": "Free disk space immediately or export old evidence",
        }
    if disk.percent >= 90.0:
        return {
            "status": "degraded",
            "ready": disk.percent < disk_ready_threshold,
            "mount_missing": False,
            "disk_percent": disk_percent,
            "free_percent": free_percent,
            "degraded_reason": None,
            "detail": f"Disk usage high ({disk_percent:.1f}% used, {free_percent:.1f}% free)",
            "action": "Export or remove old evidence",
        }
    if disk.percent >= 80.0:
        return {
            "status": "warning",
            "ready": True,
            "mount_missing": False,
            "disk_percent": disk_percent,
            "free_percent": free_percent,
            "degraded_reason": None,
            "detail": f"{free_percent:.1f}% free ({disk_percent:.1f}% used)",
            "action": None,
        }
    return {
        "status": "ok",
        "ready": True,
        "mount_missing": False,
        "disk_percent": disk_percent,
        "free_percent": free_percent,
        "degraded_reason": None,
        "detail": f"{free_percent:.1f}% free",
        "action": None,
    }


def _probe_models_and_pad(config, *, manifest: dict | None = None) -> dict:
    """Check YOLO detector, face recognition models, and PAD model provisioning."""
    from sentinel.faces.model_manifest import pad_model_status  # noqa: PLC0415

    is_prod = str(getattr(config, "environment", "")).strip().lower() == "production"
    detector_ok = (
        bool(manifest["model_ready"])
        if isinstance(manifest, dict) and "model_ready" in manifest
        else model_is_provisioned(config)
    )
    faces_enabled = bool(getattr(config.faces, "enabled", True))
    faces_ok = face_models_provisioned(config) if faces_enabled else True
    pad_policy = str(getattr(config.faces, "pad_policy", "required"))
    pad_required = faces_enabled and pad_policy == "required"
    if faces_enabled and pad_policy != "disabled":
        pad_ok, pad_reason = pad_model_status(config)
    else:
        pad_ok, pad_reason = True, None

    missing_reasons: list[str] = []
    missing_labels: list[str] = []
    if not detector_ok:
        missing_reasons.append("detector_model_missing")
        missing_labels.append("detector")
    if faces_enabled and not faces_ok:
        missing_reasons.append("face_models_missing")
        missing_labels.append("face_models")
    if pad_required and not pad_ok:
        missing_reasons.append("pad_model_missing")
        missing_labels.append("pad_model")

    if not missing_labels:
        status = "ok"
        ready = True
        degraded_reasons: list[str] = []
        detail = f"Detector ({config.inference.model_name}), face models, and PAD ({pad_policy}) verified"
        action = None
    elif is_prod:
        status = "degraded"
        ready = False
        degraded_reasons = missing_reasons
        detail = f"Missing required production models: {', '.join(missing_labels)}"
        action = "Provision missing detector/face/PAD model artifacts before serving production traffic"
    else:
        status = "warning"
        ready = True
        degraded_reasons = []
        detail = f"Unprovisioned model artifacts in non-production: {', '.join(missing_labels)}"
        action = None

    return {
        "status": status,
        "ready": ready,
        "detector_provisioned": detector_ok,
        "face_models_provisioned": faces_ok,
        "faces_enabled": faces_enabled,
        "pad_policy": pad_policy,
        "pad_verified": pad_ok,
        "pad_reason": pad_reason,
        "degraded_reasons": degraded_reasons,
        "detail": detail,
        "action": action,
    }


def _probe_key_vault() -> dict:
    """Inspect HardwareRootOfTrust / KeyVault custody assurance truthfully."""
    try:
        from sentinel.security.hardware_rot import HardwareRootOfTrust  # noqa: PLC0415

        rot_status = HardwareRootOfTrust().status()
        custody = str(rot_status.get("custody_assurance") or "host_bound_only")
        backend_type = str(rot_status.get("backend_type") or "unknown")
        tpm2_active = custody == "hardware_tpm2"
        wrap_separated = bool(rot_status.get("wrap_key_separated", False))
        if custody in {"hardware_tpm2", "external_secret_kms"}:
            return {
                "status": "ok",
                "ready": True,
                "custody_assurance": custody,
                "backend_type": backend_type,
                "tpm2_active": tpm2_active,
                "wrap_key_separated": wrap_separated,
                "degraded_reason": None,
                "detail": f"KeyVault custody active ({custody}, backend={backend_type})",
                "action": None,
            }
        return {
            "status": "warning",
            "ready": True,
            "custody_assurance": custody,
            "backend_type": backend_type,
            "tpm2_active": False,
            "wrap_key_separated": wrap_separated,
            "degraded_reason": None,
            "detail": (
                f"KeyVault using host-bound software ratchet ({custody}); "
                "configure TPM 2.0 or SENTINEL_VAULT_WRAP_KEY_FILE for hardware/KMS custody"
            ),
            "action": None,
        }
    except Exception:
        logger.warning("KeyVault readiness probe failed", exc_info=True)
        return {
            "status": "critical",
            "ready": False,
            "custody_assurance": "unavailable",
            "backend_type": "unavailable",
            "tpm2_active": False,
            "wrap_key_separated": False,
            "degraded_reason": "key_vault_unavailable",
            "detail": "KeyVault root-of-trust could not be inspected",
            "action": "Verify KeyVault directory permissions and wrapping key configuration",
        }


async def collect_dependency_readiness(
    request: Request,
    config,
    *,
    engine=None,
    session: AsyncSession | None = None,
    manifest: dict | None = None,
    camera_ids: list[int] | None = None,
    storage_ready_threshold: float = 95.0,
) -> dict:
    """Probe all 11 real Sentinel dependencies with bounded timeouts and zero PII/secrets."""
    from sentinel.faces.service import HEARTBEAT_KEY, read_heartbeat  # noqa: PLC0415
    from sentinel.maintenance import pending_vacuum  # noqa: PLC0415
    from sentinel.models.base import get_session as _get_db_session  # noqa: PLC0415
    from sentinel.storage.cleanup_outbox import outbox_health_counts  # noqa: PLC0415
    from sentinel.utils.camera_source import (  # noqa: PLC0415
        inspect_camera_credential_protection,
    )

    is_prod = str(getattr(config, "environment", "")).strip().lower() == "production"
    degraded_reasons: list[str] = []

    def _add_reason(code: str | None) -> None:
        if code and code not in degraded_reasons:
            degraded_reasons.append(code)

    # 1. Database (SELECT 1)
    db_ok = False
    vacuum_pending = False
    db_engine = engine if engine is not None else getattr(request.app.state, "engine", None)
    if session is not None:
        try:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=2.0)
            db_ok = True
            if session.bind is not None:
                vacuum_pending = bool(
                    await asyncio.wait_for(pending_vacuum(session.bind), timeout=1.5)
                )
        except Exception:
            db_ok = False
    elif db_engine is not None:
        try:
            async with db_engine.connect() as connection:
                await asyncio.wait_for(connection.execute(text("SELECT 1")), timeout=2.0)
            db_ok = True
        except Exception:
            db_ok = False
    if not db_ok:
        _add_reason("database_unavailable")

    database_check = {
        "status": "ok" if db_ok else "critical",
        "ready": db_ok,
        "detail": (
            "Database query completed · pending vacuum (post-upgrade maintenance runs automatically)"
            if db_ok and vacuum_pending
            else ("Database query completed" if db_ok else "Database unavailable")
        ),
        "action": None if db_ok else "Check database connectivity and credentials",
    }

    # 2. Primary Redis (PING) + worker/queue telemetry
    redis_main_ok = False
    inference_status = None
    faces_beat = None
    alert_dead_letter: int | None = None
    watchdog_health: dict | None = None
    cameras_online = 0

    r_main = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=1.5,
        socket_timeout=1.5,
    )
    try:
        redis_main_ok = bool(await asyncio.wait_for(r_main.ping(), timeout=2.0))
        if redis_main_ok:
            if hasattr(r_main, "get"):
                try:
                    raw_inf = await asyncio.wait_for(
                        r_main.get(INFERENCE_STATUS_KEY), timeout=1.0
                    )
                    inference_status = read_inference_status(raw_inf)
                except Exception:
                    inference_status = None
                try:
                    raw_faces = await asyncio.wait_for(
                        r_main.get(HEARTBEAT_KEY), timeout=1.0
                    )
                    faces_beat = read_heartbeat(raw_faces)
                except Exception:
                    faces_beat = None
                try:
                    raw_wd = await asyncio.wait_for(
                        r_main.get("sentinel:health"), timeout=1.0
                    )
                    if raw_wd:
                        parsed_wd = json.loads(raw_wd)
                        if isinstance(parsed_wd, dict):
                            watchdog_health = parsed_wd
                except Exception:
                    watchdog_health = None
            if hasattr(r_main, "xlen"):
                try:
                    alert_dead_letter = int(
                        await asyncio.wait_for(
                            r_main.xlen("sentinel:alerts:dead-letter"), timeout=1.0
                        )
                    )
                except Exception:
                    alert_dead_letter = None
            if camera_ids and hasattr(r_main, "mget"):
                try:
                    values = await asyncio.wait_for(
                        r_main.mget([f"sentinel:heartbeat:{cid}" for cid in camera_ids]),
                        timeout=1.0,
                    )
                    cameras_online = sum(v is not None for v in values)
                except Exception:
                    cameras_online = 0
    except Exception:
        redis_main_ok = False
    finally:
        try:
            await r_main.aclose()
        except Exception:
            pass

    if not redis_main_ok:
        _add_reason("redis_main_unavailable")

    redis_main_check = {
        "status": "ok" if redis_main_ok else "critical",
        "ready": redis_main_ok,
        "detail": "Connected" if redis_main_ok else "Unavailable",
        "action": None if redis_main_ok else "Start or reconnect primary Redis",
    }

    # 3. Transient Redis (PING)
    transient_url = str(getattr(config.redis, "transient_url", _DEFAULT_TRANSIENT_REDIS_URL))
    transient_explicit = (
        is_prod
        or transient_url != _DEFAULT_TRANSIENT_REDIS_URL
        or bool(os.getenv("SENTINEL_REDIS__TRANSIENT_URL"))
        or bool(os.getenv("SENTINEL_REDIS_TRANSIENT_URL"))
    )
    redis_transient_ok = False
    r_transient = redis_async.from_url(
        transient_url,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
    )
    try:
        redis_transient_ok = bool(await asyncio.wait_for(r_transient.ping(), timeout=1.5))
    except Exception:
        redis_transient_ok = False
    finally:
        try:
            await r_transient.aclose()
        except Exception:
            pass

    if redis_transient_ok:
        redis_transient_check = {
            "status": "ok",
            "ready": True,
            "detail": "Connected",
            "action": None,
        }
    elif transient_explicit:
        _add_reason("redis_transient_unavailable")
        redis_transient_check = {
            "status": "degraded",
            "ready": False,
            "detail": "Transient Redis unavailable (live video relay degraded)",
            "action": "Start or reconnect redis-transient",
        }
    else:
        redis_transient_check = {
            "status": "warning",
            "ready": True,
            "detail": "Transient Redis not running (optional in non-production)",
            "action": None,
        }

    # 4. Startup validation
    startup_report = getattr(request.app.state, "startup_validation", None)
    if startup_report is None:
        startup_report = validate_startup_config(config, role="api")
    if not startup_report.ok:
        _add_reason("startup_validation_failed")
    startup_check = {
        "status": (
            "ok"
            if startup_report.ok and not startup_report.warnings
            else ("warning" if startup_report.ok else "critical")
        ),
        "ready": bool(startup_report.ok),
        "error_count": len(startup_report.errors),
        "warning_count": len(startup_report.warnings),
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
    }

    # 5. Camera credential protection
    cred_ok = False
    credential_protection = "unresolved"
    unresolved_camera_count = 0
    if db_ok and (session is not None or db_engine is not None):
        try:
            cred_target = session if session is not None else db_engine
            cred_status = await asyncio.wait_for(
                inspect_camera_credential_protection(cred_target),
                timeout=2.0,
            )
            cred_ok = bool(cred_status["ready"])
            credential_protection = str(cred_status["status"])
            unresolved_camera_count = int(cred_status["unresolved_camera_count"])
        except Exception:
            logger.warning(
                "Camera credential readiness check failed; marking readiness degraded",
                exc_info=True,
            )
            cred_ok = False
            credential_protection = "unresolved"
            unresolved_camera_count = 0
    if not cred_ok:
        _add_reason("camera_credentials_unresolved")
    if cred_ok:
        cred_detail = "All stored RTSP camera credentials verified encrypted"
    elif unresolved_camera_count > 0:
        cred_detail = f"{unresolved_camera_count} camera(s) have unprotected RTSP credentials"
    else:
        cred_detail = "Unresolved camera credential migration checkpoint requires verification"
    camera_credentials_check = {
        "status": "ok" if cred_ok else "critical",
        "ready": cred_ok,
        "credential_protection": credential_protection,
        "unresolved_camera_count": unresolved_camera_count,
        "detail": cred_detail,
        "action": (
            None
            if cred_ok
            else "Run `sentinelctl cameras verify-credentials --repair` to encrypt unresolved camera credentials"
        ),
    }

    # 6. Cleanup outbox (dead_letter / failed / pending)
    outbox_counts = {"pending": 0, "failed": 0, "dead_letter": 0}
    outbox_probe_ok = False
    if db_ok:
        try:
            if session is not None:
                outbox_counts = await asyncio.wait_for(
                    outbox_health_counts(session), timeout=2.0
                )
            elif db_engine is not None:
                async for probe_sess in _get_db_session(db_engine):
                    outbox_counts = await asyncio.wait_for(
                        outbox_health_counts(probe_sess), timeout=2.0
                    )
                    break
            outbox_probe_ok = True
        except Exception as exc:
            err_lower = str(exc).lower()
            if not is_prod and (
                "no such table" in err_lower or "does not exist" in err_lower
            ):
                outbox_probe_ok = True
            else:
                logger.warning("Cleanup outbox readiness probe failed: %s", exc)
                outbox_probe_ok = False

    dead_letter_count = int(outbox_counts.get("dead_letter", 0))
    failed_count = int(outbox_counts.get("failed", 0))
    pending_count = int(outbox_counts.get("pending", 0))
    if not db_ok or not outbox_probe_ok:
        _add_reason("cleanup_outbox_unavailable")
        cleanup_outbox_check = {
            "status": "degraded",
            "ready": False,
            "pending": pending_count,
            "failed": failed_count,
            "dead_letter": dead_letter_count,
            "detail": "Cleanup outbox status could not be queried",
            "action": "Verify database connectivity and cleanup_outbox_items table",
        }
    elif dead_letter_count > 0:
        _add_reason("cleanup_outbox_dead_letter")
        cleanup_outbox_check = {
            "status": "critical",
            "ready": False,
            "pending": pending_count,
            "failed": failed_count,
            "dead_letter": dead_letter_count,
            "detail": f"{dead_letter_count} dead-letter and {failed_count} failed cleanup outbox item(s)",
            "action": "Inspect and replay dead-letter cleanup_outbox_items before resuming normal operation",
        }
    elif failed_count > 0:
        cleanup_outbox_check = {
            "status": "warning",
            "ready": True,
            "pending": pending_count,
            "failed": failed_count,
            "dead_letter": 0,
            "detail": f"{failed_count} cleanup outbox item(s) retrying ({pending_count} pending)",
            "action": None,
        }
    else:
        cleanup_outbox_check = {
            "status": "ok",
            "ready": True,
            "pending": pending_count,
            "failed": 0,
            "dead_letter": 0,
            "detail": f"Healthy ({pending_count} pending, 0 failed, 0 dead-letter)",
            "action": None,
        }

    # 7. Storage mount existence & disk usage
    storage_mount_check = await asyncio.wait_for(
        asyncio.to_thread(
            _probe_storage_mount,
            config,
            disk_ready_threshold=storage_ready_threshold,
        ),
        timeout=1.5,
    )
    _add_reason(storage_mount_check.get("degraded_reason"))

    # 8. Models & PAD
    models_and_pad_check = await asyncio.wait_for(
        asyncio.to_thread(_probe_models_and_pad, config, manifest=manifest),
        timeout=1.5,
    )
    for reason in models_and_pad_check.get("degraded_reasons", []):
        _add_reason(reason)

    # 9. KeyVault / HardwareRootOfTrust custody
    key_vault_check = await asyncio.wait_for(
        asyncio.to_thread(_probe_key_vault),
        timeout=1.5,
    )
    _add_reason(key_vault_check.get("degraded_reason"))

    # 10. MediaMTX WHEP reachability (when whep_enabled=True)
    whep_enabled = bool(getattr(config.streaming, "whep_enabled", False))
    if not whep_enabled:
        mediamtx_whep_check = {
            "status": "ok",
            "ready": True,
            "enabled": False,
            "reachable": None,
            "detail": "WHEP streaming disabled (streaming.whep_enabled=false)",
            "action": None,
        }
    else:
        mediamtx_url = str(
            getattr(config.streaming, "mediamtx_rtsp_url", "rtsp://mediamtx:8554")
        )
        mtx_ok, mtx_detail = await _probe_mediamtx_reachability(
            mediamtx_url, timeout=1.0
        )
        if not mtx_ok:
            _add_reason("mediamtx_unreachable")
        mediamtx_whep_check = {
            "status": "ok" if mtx_ok else "degraded",
            "ready": mtx_ok,
            "enabled": True,
            "reachable": mtx_ok,
            "detail": mtx_detail,
            "action": None if mtx_ok else "Start MediaMTX (--profile whep) or disable streaming.whep_enabled",
        }

    # 11. Workers & queues (inference freshness, faces heartbeat freshness, alert dead-letter, watchdog safe_mode)
    now_ts = time.time()
    inf_state = (
        str(inference_status.get("state") or "")
        if isinstance(inference_status, dict)
        else ""
    )
    inf_updated_at = (
        inference_status.get("updated_at")
        if isinstance(inference_status, dict)
        else None
    )
    inf_age_s: float | None = None
    if isinstance(inf_updated_at, (int, float)) and not isinstance(inf_updated_at, bool):
        inf_age_s = max(0.0, now_ts - float(inf_updated_at))
    inference_fresh = (
        inf_state == "running"
        and (inf_age_s is None or inf_age_s <= _INFERENCE_FRESHNESS_MAX_AGE_S)
    )
    faces_enabled = bool(getattr(config.faces, "enabled", True))
    faces_fresh = (
        True
        if not faces_enabled
        else bool(faces_beat and faces_beat.get("state") == "ready")
    )
    watchdog_safe_mode = bool(
        isinstance(watchdog_health, dict) and watchdog_health.get("safe_mode")
    )

    worker_degraded: list[str] = []
    worker_warnings: list[str] = []
    if alert_dead_letter is not None and alert_dead_letter > 0:
        worker_degraded.append("alert_stream_dead_letter")
    if watchdog_safe_mode:
        worker_degraded.append("watchdog_safe_mode")
    # Inference and faces containers depend on `api` becoming healthy first in
    # docker-compose.yml (`depends_on: api: condition: service_healthy`). Surface
    # stale downstream worker heartbeats visibly without failing `api`'s own
    # `/api/ready` healthcheck in a circular startup deadlock.
    if not inference_fresh:
        worker_warnings.append("inference_worker_stale")
    if faces_enabled and not faces_fresh:
        worker_warnings.append("faces_worker_stale")
    for reason in worker_degraded:
        _add_reason(reason)

    if worker_degraded:
        wq_status = "degraded"
        wq_ready = False
        wq_detail = f"Worker/queue degradation: {', '.join(worker_degraded + worker_warnings)}"
        wq_action = "Inspect inference/faces worker heartbeats, watchdog safe_mode, and sentinel:alerts:dead-letter"
    elif worker_warnings:
        wq_status = "warning"
        wq_ready = True
        wq_detail = (
            f"Downstream worker heartbeats pending/stale ({', '.join(worker_warnings)}; "
            f"inference={'ok' if inference_fresh else 'absent'}, "
            f"faces={'ok' if faces_fresh else 'absent'}, "
            f"alert_dead_letter={alert_dead_letter if alert_dead_letter is not None else 0})"
        )
        wq_action = "Verify inference and faces worker containers are running and publishing heartbeats"
    else:
        wq_status = "ok"
        wq_ready = True
        wq_detail = (
            f"Inference & faces heartbeats fresh; alert dead-letter queue length "
            f"{alert_dead_letter if alert_dead_letter is not None else 0}"
        )
        wq_action = None

    workers_and_queues_check = {
        "status": wq_status,
        "ready": wq_ready,
        "inference_fresh": inference_fresh,
        "faces_fresh": faces_fresh,
        "alert_dead_letter": alert_dead_letter if alert_dead_letter is not None else 0,
        "watchdog_safe_mode": watchdog_safe_mode,
        "detail": wq_detail,
        "action": wq_action,
    }

    checks_map = {
        "database": {
            "status": database_check["status"],
            "ready": database_check["ready"],
            "detail": database_check["detail"],
        },
        "redis_main": {
            "status": redis_main_check["status"],
            "ready": redis_main_check["ready"],
            "detail": redis_main_check["detail"],
        },
        "redis_transient": {
            "status": redis_transient_check["status"],
            "ready": redis_transient_check["ready"],
            "detail": redis_transient_check["detail"],
        },
        "startup_validation": {
            "status": startup_check["status"],
            "ready": startup_check["ready"],
            "error_count": startup_check["error_count"],
            "warning_count": startup_check["warning_count"],
            "detail": startup_check["detail"],
        },
        "camera_credentials": {
            "status": camera_credentials_check["status"],
            "ready": camera_credentials_check["ready"],
            "credential_protection": credential_protection,
            "unresolved_camera_count": unresolved_camera_count,
            "detail": camera_credentials_check["detail"],
        },
        "cleanup_outbox": {
            "status": cleanup_outbox_check["status"],
            "ready": cleanup_outbox_check["ready"],
            "pending": cleanup_outbox_check["pending"],
            "failed": cleanup_outbox_check["failed"],
            "dead_letter": cleanup_outbox_check["dead_letter"],
            "detail": cleanup_outbox_check["detail"],
        },
        "storage_mount": {
            "status": storage_mount_check["status"],
            "ready": storage_mount_check["ready"],
            "mount_missing": storage_mount_check["mount_missing"],
            "disk_percent": storage_mount_check["disk_percent"],
            "free_percent": storage_mount_check["free_percent"],
            "detail": storage_mount_check["detail"],
        },
        "models_and_pad": {
            "status": models_and_pad_check["status"],
            "ready": models_and_pad_check["ready"],
            "detector_provisioned": models_and_pad_check["detector_provisioned"],
            "face_models_provisioned": models_and_pad_check["face_models_provisioned"],
            "pad_policy": models_and_pad_check["pad_policy"],
            "pad_verified": models_and_pad_check["pad_verified"],
            "detail": models_and_pad_check["detail"],
        },
        "key_vault": {
            "status": key_vault_check["status"],
            "ready": key_vault_check["ready"],
            "custody_assurance": key_vault_check["custody_assurance"],
            "backend_type": key_vault_check["backend_type"],
            "tpm2_active": key_vault_check["tpm2_active"],
            "wrap_key_separated": key_vault_check["wrap_key_separated"],
            "detail": key_vault_check["detail"],
        },
        "mediamtx_whep": {
            "status": mediamtx_whep_check["status"],
            "ready": mediamtx_whep_check["ready"],
            "enabled": mediamtx_whep_check["enabled"],
            "reachable": mediamtx_whep_check["reachable"],
            "detail": mediamtx_whep_check["detail"],
        },
        "workers_and_queues": {
            "status": workers_and_queues_check["status"],
            "ready": workers_and_queues_check["ready"],
            "inference_fresh": workers_and_queues_check["inference_fresh"],
            "faces_fresh": workers_and_queues_check["faces_fresh"],
            "alert_dead_letter": workers_and_queues_check["alert_dead_letter"],
            "watchdog_safe_mode": workers_and_queues_check["watchdog_safe_mode"],
            "detail": workers_and_queues_check["detail"],
        },
    }

    return {
        "ready": len(degraded_reasons) == 0,
        "status": "ok" if len(degraded_reasons) == 0 else "degraded",
        "degraded_reasons": degraded_reasons,
        "checks": checks_map,
        "check_actions": {
            "database": database_check["action"],
            "redis_main": redis_main_check["action"],
            "redis_transient": redis_transient_check["action"],
            "startup_validation": startup_check["action"],
            "camera_credentials": camera_credentials_check["action"],
            "cleanup_outbox": cleanup_outbox_check["action"],
            "storage_mount": storage_mount_check["action"],
            "models_and_pad": models_and_pad_check["action"],
            "key_vault": key_vault_check["action"],
            "mediamtx_whep": mediamtx_whep_check["action"],
            "workers_and_queues": workers_and_queues_check["action"],
        },
        "startup_report": startup_report,
        "credential_protection": credential_protection,
        "unresolved_camera_count": unresolved_camera_count,
        "database_connected": db_ok,
        "redis_connected": redis_main_ok,
        "inference_status": inference_status,
        "faces_beat": faces_beat,
        "cameras_online": cameras_online,
    }


@router.get("/readiness")
async def get_readiness_center(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Actionable edge-appliance readiness, scoped to the current tenant."""
    require_owner_or_admin(user)
    config = load_config()
    camera_result = await session.execute(
        select(Camera).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    cameras = camera_result.scalars().all()
    manifest = capability_manifest(config)

    dep = await collect_dependency_readiness(
        request,
        config,
        session=session,
        manifest=manifest,
        camera_ids=[c.id for c in cameras],
        storage_ready_threshold=90.0,
    )
    dep_checks = dep["checks"]
    if not user.is_platform_admin and not dep_checks["camera_credentials"]["ready"]:
        from sentinel.utils.camera_source import scan_unprotected_camera_uris  # noqa: PLC0415

        try:
            tenant_unprotected = [
                row
                for row in await scan_unprotected_camera_uris(session)
                if row.get("tenant_id") == user.tenant_id
            ]
            scoped_count = len(tenant_unprotected)
        except Exception:
            scoped_count = 0
        dep_checks = {
            **dep_checks,
            "camera_credentials": {
                **dep_checks["camera_credentials"],
                "unresolved_camera_count": scoped_count,
                "detail": (
                    f"{scoped_count} camera(s) in this tenant have unprotected RTSP credentials"
                    if scoped_count > 0
                    else "Camera credential protection requires platform administrator review"
                ),
            },
        }
    actions = dep["check_actions"]
    startup_report = dep["startup_report"]
    online = dep["cameras_online"]
    inference_status = dep["inference_status"]
    faces_beat = dep["faces_beat"]

    gpu_check = _gpu_check(inference_status)
    faces_check = _faces_check(faces_beat, config.faces.enabled)
    cameras_ready = bool(cameras) and online == len(cameras)
    model_ready = bool(manifest["model_ready"])

    checks = [
        {
            "key": "database",
            "ready": dep_checks["database"]["ready"],
            "status": dep_checks["database"]["status"],
            "detail": dep_checks["database"]["detail"],
            "action": actions["database"],
        },
        {
            "key": "camera_credentials",
            "ready": dep_checks["camera_credentials"]["ready"],
            "status": dep_checks["camera_credentials"]["status"],
            "detail": dep_checks["camera_credentials"]["detail"],
            "action": actions["camera_credentials"],
        },
        {
            "key": "redis",
            "ready": dep_checks["redis_main"]["ready"],
            "status": dep_checks["redis_main"]["status"],
            "detail": dep_checks["redis_main"]["detail"],
            "action": actions["redis_main"],
        },
        {
            "key": "redis_transient",
            "ready": dep_checks["redis_transient"]["ready"],
            "status": dep_checks["redis_transient"]["status"],
            "detail": dep_checks["redis_transient"]["detail"],
            "action": actions["redis_transient"],
        },
        {
            "key": "cleanup_outbox",
            "ready": dep_checks["cleanup_outbox"]["ready"],
            "status": dep_checks["cleanup_outbox"]["status"],
            "detail": dep_checks["cleanup_outbox"]["detail"],
            "action": actions["cleanup_outbox"],
        },
        {
            "key": "model",
            "ready": model_ready,
            "status": "ok" if model_ready else "degraded",
            "detail": (
                f"{manifest['model']} ({manifest['precision']})"
                if model_ready
                else "Verified model artifact is missing"
            ),
            "action": (
                None
                if model_ready
                else "Run scripts/download_models.py"
            ),
        },
        {
            "key": "models_and_pad",
            "ready": dep_checks["models_and_pad"]["ready"],
            "status": dep_checks["models_and_pad"]["status"],
            "detail": dep_checks["models_and_pad"]["detail"],
            "action": actions["models_and_pad"],
        },
        gpu_check,
        faces_check,
        {
            "key": "cameras",
            "ready": cameras_ready,
            "status": "ok" if cameras_ready else "degraded",
            "detail": f"{online} of {len(cameras)} online",
            "action": (
                None
                if cameras_ready
                else "Open Cameras and run commissioning"
            ),
        },
        {
            "key": "storage",
            "ready": dep_checks["storage_mount"]["ready"],
            "status": dep_checks["storage_mount"]["status"],
            "detail": dep_checks["storage_mount"]["detail"],
            "action": actions["storage_mount"],
        },
        {
            "key": "storage_mount",
            "ready": dep_checks["storage_mount"]["ready"],
            "status": dep_checks["storage_mount"]["status"],
            "detail": dep_checks["storage_mount"]["detail"],
            "action": actions["storage_mount"],
        },
        {
            "key": "key_vault",
            "ready": dep_checks["key_vault"]["ready"],
            "status": dep_checks["key_vault"]["status"],
            "detail": dep_checks["key_vault"]["detail"],
            "action": actions["key_vault"],
        },
        {
            "key": "mediamtx_whep",
            "ready": dep_checks["mediamtx_whep"]["ready"],
            "status": dep_checks["mediamtx_whep"]["status"],
            "detail": dep_checks["mediamtx_whep"]["detail"],
            "action": actions["mediamtx_whep"],
        },
        {
            "key": "workers_and_queues",
            "ready": dep_checks["workers_and_queues"]["ready"],
            "status": dep_checks["workers_and_queues"]["status"],
            "detail": dep_checks["workers_and_queues"]["detail"],
            "action": actions["workers_and_queues"],
        },
        {
            "key": "startup_validation",
            "ready": dep_checks["startup_validation"]["ready"],
            "status": dep_checks["startup_validation"]["status"],
            "detail": dep_checks["startup_validation"]["detail"],
            "action": actions["startup_validation"],
        },
    ]
    return {
        "ready": all(check["ready"] for check in checks),
        "status": dep["status"],
        "degraded_reasons": dep["degraded_reasons"],
        "architecture": platform_lib.machine().lower(),
        "resource_mode": config.inference.resource_mode,
        "credential_protection": dep["credential_protection"],
        "checks": checks,
        "dependency_checks": dep_checks,
        "startup_validation": startup_report.summary_dict(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _faces_check(beat: dict | None, enabled: bool) -> dict:
    """Face recognition is a front-line feature: its GPU service must report in."""
    if not enabled:
        return {
            "key": "faces",
            "ready": True,
            "status": "ok",
            "detail": "Face recognition is switched off (faces.enabled=false)",
            "action": None,
        }
    if beat and beat.get("state") == "ready":
        return {
            "key": "faces",
            "ready": True,
            "status": "ok",
            "detail": "Faces service running on the GPU",
            "action": None,
        }
    return {
        "key": "faces",
        "ready": False,
        "status": "degraded",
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
            "status": "ok",
            "detail": f"{gpu['name']} (CUDA {gpu.get('cuda_version') or '?'})",
            "action": None,
        }
    if status and status.get("state") == "gpu_unavailable":
        return {
            "key": "gpu",
            "ready": False,
            "status": "critical",
            "detail": status.get("reason") or "No usable GPU",
            "action": "Inference is stopped. Install an NVIDIA GPU with drivers and the NVIDIA container runtime.",
        }
    return {
        "key": "gpu",
        "ready": False,
        "status": "degraded",
        "detail": "Inference service is not reporting",
        "action": "Start the inference service on a host with an NVIDIA GPU",
    }


@router.get("/outbound-map")
async def get_outbound_map(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Show what may leave the appliance without revealing credentials."""
    require_owner_or_admin(user)
    result = await session.execute(
        select(Webhook).where(Webhook.tenant_id == user.tenant_id)
    )
    webhooks = [
        {
            "kind": "webhook",
            "destination_host": _safe_url_hostname(webhook.url),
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
    remote_host = _safe_url_hostname(remote.admin_url) if remote.admin_url else None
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
    require_owner_or_admin(user)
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
    require_owner_or_admin(user)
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
