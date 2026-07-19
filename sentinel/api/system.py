"""System health, status, and admin endpoints."""

from __future__ import annotations

import json
import logging
import os
import platform as platform_lib
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
import psutil
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
import redis as redis_lib

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident
from sentinel.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/system", tags=["system"])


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
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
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
    model_path = Path("/proc/device-tree/model")
    try:
        if model_path.exists():
            model = model_path.read_text(errors="ignore").replace("\x00", "").strip()
            return _clean_hardware_name(model) if model else None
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
    }


@router.get("/info", response_model=SystemInfoResponse)
async def get_system_info(
    request: Request,
    user: User = Depends(get_current_user),
):
    """Return the application version and actual host hardware profile."""
    return SystemInfoResponse(
        version=request.app.version,
        **collect_hardware_info(),
    )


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
    r = redis_lib.Redis.from_url(config.redis.url)

    health_data = r.get("sentinel:health")
    if health_data is None:
        raise HTTPException(status_code=503, detail="Health data not available (watchdog may not be running)")

    data = json.loads(health_data)
    return SystemHealthResponse(**data)


# ---------------------------------------------------------------------------
# Service status — NO auth (used by monitoring systems, load balancers)
# ---------------------------------------------------------------------------

class ServiceStatusResponse(BaseModel):
    status: str  # "ok" or "degraded"
    version: str
    uptime_seconds: int
    redis: str  # "connected" or "disconnected"
    database: str  # "connected" or "disconnected"
    cameras_total: int
    cameras_online: int


@router.get("/status", response_model=ServiceStatusResponse)
async def get_service_status(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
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

    # Redis connectivity
    redis_status = "connected"
    try:
        r = redis_lib.Redis.from_url(config.redis.url, socket_connect_timeout=2)
        r.ping()
    except Exception:
        redis_status = "disconnected"

    # Database connectivity — we already have a session; run a trivial query
    db_status = "connected"
    try:
        await session.execute(select(func.count()).select_from(Camera))
    except Exception:
        db_status = "disconnected"

    # Camera counts
    cameras_total = 0
    cameras_online = 0
    try:
        total_result = await session.execute(
            select(func.count()).select_from(Camera)
        )
        cameras_total = total_result.scalar_one()

        online_result = await session.execute(
            select(func.count()).select_from(Camera).where(Camera.is_online.is_(True))
        )
        cameras_online = online_result.scalar_one()
    except Exception:
        logger.warning("Failed to query camera counts for status endpoint")

    overall_status = "ok" if redis_status == "connected" and db_status == "connected" else "degraded"

    return ServiceStatusResponse(
        status=overall_status,
        version=version,
        uptime_seconds=uptime_seconds,
        redis=redis_status,
        database=db_status,
        cameras_total=cameras_total,
        cameras_online=cameras_online,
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

    # Database file size (extract file path from SQLite URL)
    db_size = 0
    db_url = config.database.url
    if "sqlite" in db_url:
        # Format: sqlite+aiosqlite:////path/to/db
        db_path = db_url.split("///")[-1]
        if db_path and os.path.isfile(db_path):
            db_size = os.path.getsize(db_path)

    # Clips directory size
    clips_size = 0
    clips_dir = Path(config.storage.clips_dir)
    if clips_dir.is_dir():
        try:
            clips_size = sum(f.stat().st_size for f in clips_dir.rglob("*") if f.is_file())
        except OSError:
            logger.warning("Failed to calculate clips directory size")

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


@router.get("/storage", response_model=StorageEstimateResponse)
async def get_storage_estimate(
    alerts_per_day: int = 10,
    user: User = Depends(get_current_user),
):
    """Estimate storage capacity and days remaining."""
    from sentinel.storage.compression import estimate_storage_days

    config = load_config()
    return estimate_storage_days(
        clips_dir=config.storage.clips_dir,
        alerts_per_day=alerts_per_day,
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
