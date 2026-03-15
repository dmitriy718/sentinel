"""System health and admin endpoints."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
import redis as redis_lib

from sentinel.api.deps import get_current_user
from sentinel.config import load_config
from sentinel.models.user import User

router = APIRouter(prefix="/api/system", tags=["system"])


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
