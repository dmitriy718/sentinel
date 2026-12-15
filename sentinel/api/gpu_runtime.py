"""System GPU Runtime telemetry and VoI bandit trajectory export endpoints.

Mounted under ``/api/system/gpu`` via :mod:`sentinel.api.system` so
``sentinel/main.py`` does not need modification:

* ``GET /api/system/gpu/ledger``                — 8 GB VRAM partition & P2 zeroization state
* ``GET /api/system/gpu/voi-schedule``          — Dual-Ascent Lagrangian VoI shadow price & actions
* ``GET /api/system/gpu/nvml``                  — 1 Hz NVML GPU temperature/power & PID budget
* ``GET /api/system/gpu/export-voi-trajectories`` — Owner-gated non-biometric bandit tuples
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
import redis.asyncio as redis_async

from sentinel.api.deps import get_current_user, require_owner
from sentinel.config import load_config
from sentinel.gpu_runtime.nvml_governor import (
    NVML_PID_REDIS_KEY,
    get_default_nvml_governor,
)
from sentinel.gpu_runtime.voi_scheduler import (
    TRAJECTORY_FIELDS,
    VOI_SCHEDULE_REDIS_KEY,
    VOI_TRAJECTORIES_REDIS_KEY,
    get_default_voi_scheduler,
)
from sentinel.gpu_runtime.vram_ledger import (
    LEDGER_REDIS_KEY,
    get_default_vram_ledger,
)
from sentinel.models.user import User

logger = logging.getLogger("sentinel.api.gpu_runtime")

router = APIRouter(prefix="/gpu", tags=["gpu-runtime"])


async def _read_redis_json(key: str) -> Any | None:
    config = load_config()
    client = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
    )
    try:
        raw = await client.get(key)
    except Exception:
        return None
    finally:
        await client.aclose()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _sanitize_trajectory_row(row: Any) -> dict[str, float | int] | None:
    if not isinstance(row, dict):
        return None
    if not all(k in row for k in TRAJECTORY_FIELDS):
        return None
    try:
        return {
            "kinematic_entropy": round(float(row["kinematic_entropy"]), 6),
            "epistemic_sd": round(float(row["epistemic_sd"]), 6),
            "zone_risk": round(float(row["zone_risk"]), 6),
            "nvml_headroom": round(float(row["nvml_headroom"]), 6),
            "action_a": int(row["action_a"]),
            "gpu_ms": round(float(row["gpu_ms"]), 4),
            "alert_info_gain": round(float(row["alert_info_gain"]), 6),
        }
    except (TypeError, ValueError):
        return None


@router.get("/ledger")
async def get_gpu_vram_ledger(
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return deterministic 8 GB VRAM partition & P2 biometric zeroization receipts."""
    cached = await _read_redis_json(LEDGER_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **cached}
    return {"source": "local_ledger", **get_default_vram_ledger().snapshot()}


@router.get("/voi-schedule")
async def get_gpu_voi_schedule(
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return latest Dual-Ascent Lagrangian VoI shadow price and camera action map."""
    cached = await _read_redis_json(VOI_SCHEDULE_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **cached}
    return {"source": "local_scheduler", **get_default_voi_scheduler().snapshot()}


@router.get("/nvml")
async def get_gpu_nvml_pid(
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return 1 Hz NVML GPU thermal/power probe and anti-windup PID budget."""
    cached = await _read_redis_json(NVML_PID_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **cached}
    gov = get_default_nvml_governor()
    state = gov.last_state or gov.step()
    return {"source": "local_governor", **state.to_dict()}


@router.get("/export-voi-trajectories")
async def export_voi_trajectories(
    limit: int = Query(512, ge=1, le=4096),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Export strictly non-biometric VoI scheduling tuples for custom bandit training."""
    require_owner(user)
    rows: list[dict[str, float | int]] = []
    cached = await _read_redis_json(VOI_TRAJECTORIES_REDIS_KEY)
    if isinstance(cached, list):
        for item in cached:
            clean = _sanitize_trajectory_row(item)
            if clean is not None:
                rows.append(clean)
    if not rows:
        for item in get_default_voi_scheduler().export_trajectories(limit=limit):
            clean = _sanitize_trajectory_row(item)
            if clean is not None:
                rows.append(clean)
    rows = rows[-limit:]
    return {
        "schema_version": 1,
        "fields": list(TRAJECTORY_FIELDS),
        "biometric_fields_present": False,
        "count": len(rows),
        "trajectories": rows,
    }
