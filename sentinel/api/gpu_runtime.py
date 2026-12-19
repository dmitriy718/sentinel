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
import time
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
import redis.asyncio as redis_async
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_platform_admin,
    require_strict_owner,
)
from sentinel.config import load_config
from sentinel.footage.policy import require_footage_owner
from sentinel.gpu_runtime.nvml_governor import (
    NVML_PID_REDIS_KEY,
    get_default_nvml_governor,
    probe_nvidia_gpu,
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
from sentinel.models.camera import Camera
from sentinel.models.pattern import PatternCameraSettings
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.utils.audit import log_audit
from sentinel.utils.tenant_scope import TenantContext, tenant_select

logger = logging.getLogger("sentinel.api.gpu_runtime")

router = APIRouter(prefix="/gpu", tags=["gpu-runtime"])


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _visible_tenant_camera_ids(
    db: AsyncSession,
    user: User,
) -> tuple[set[int], set[int]]:
    """Return ``(all_active_tenant_cam_ids, role_visible_cam_ids)``."""
    ctx = TenantContext.from_user(user)
    cam_rows = await db.execute(
        tenant_select(Camera, ctx.tenant_id, Camera.deleted_at.is_(None))
    )
    all_cam_ids = {int(cam.id) for cam in cam_rows.scalars().all()}
    if not all_cam_ids or ctx.role != "viewer":
        return all_cam_ids, set(all_cam_ids)

    shadow_rows = await db.execute(
        tenant_select(
            PatternCameraSettings,
            ctx.tenant_id,
            PatternCameraSettings.camera_id.in_(all_cam_ids),
            PatternCameraSettings.shadow.is_(True),
        )
    )
    shadow_ids = {int(row.camera_id) for row in shadow_rows.scalars().all()}
    return all_cam_ids, (all_cam_ids - shadow_ids)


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


def _filter_ledger_snapshot(snap: dict[str, Any], visible_cam_ids: set[int]) -> dict[str, Any]:
    out = dict(snap)
    out["p2_open_cameras"] = [
        c
        for c in (snap.get("p2_open_cameras") or [])
        if _safe_int(c) in visible_cam_ids
    ]
    raw_by_cam = snap.get("p2_face_kernels_by_camera")
    if isinstance(raw_by_cam, dict):
        filtered_kernels = {
            str(k): int(v)
            for k, v in raw_by_cam.items()
            if _safe_int(k) in visible_cam_ids
        }
    else:
        filtered_kernels = {}
    out["p2_face_kernels_by_camera"] = filtered_kernels
    out["p2_face_kernels_total"] = int(sum(filtered_kernels.values()))

    raw_receipts = snap.get("recent_zeroization_receipts")
    if isinstance(raw_receipts, list):
        out["recent_zeroization_receipts"] = [
            r
            for r in raw_receipts
            if isinstance(r, dict) and _safe_int(r.get("camera_id")) in visible_cam_ids
        ]
    else:
        out["recent_zeroization_receipts"] = []
    return out


def _filter_voi_snapshot(snap: dict[str, Any], visible_cam_ids: set[int]) -> dict[str, Any]:
    out = dict(snap)
    for map_key in ("actions", "camera_actions", "action_names"):
        if map_key in snap and isinstance(snap.get(map_key), dict):
            out[map_key] = {
                str(k): v
                for k, v in snap[map_key].items()
                if _safe_int(k) in visible_cam_ids
            }
    raw_pinned = snap.get("pinned_cameras")
    if isinstance(raw_pinned, list):
        out["pinned_cameras"] = [
            c for c in raw_pinned if _safe_int(c) in visible_cam_ids
        ]
    else:
        out["pinned_cameras"] = []
    return out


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


def _row_belongs_to_tenant(
    item: Any,
    *,
    tenant_id: int,
    tenant_cam_ids: set[int],
    single_tenant_appliance: bool,
) -> bool:
    if not isinstance(item, dict):
        return False
    if "tenant_id" in item and item.get("tenant_id") is not None:
        return _safe_int(item.get("tenant_id")) == tenant_id
    if "camera_id" in item and item.get("camera_id") is not None:
        return _safe_int(item.get("camera_id")) in tenant_cam_ids
    return single_tenant_appliance and bool(tenant_cam_ids)


@router.get("/ledger")
async def get_gpu_vram_ledger(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return deterministic 8 GB VRAM partition, NVML reconciliation & tenant-filtered P2 state."""
    _all_cams, visible_cams = await _visible_tenant_camera_ids(db, user)
    cached = await _read_redis_json(LEDGER_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **_filter_ledger_snapshot(cached, visible_cams)}
    ledger = get_default_vram_ledger()
    if ledger._last_nvml_reconciliation is None:
        ledger.reconcile_with_nvml()
    local_snap = ledger.snapshot()
    return {"source": "local_ledger", **_filter_ledger_snapshot(local_snap, visible_cams)}


@router.get("/voi-schedule")
async def get_gpu_voi_schedule(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return latest Dual-Ascent Lagrangian VoI shadow price and tenant camera action map."""
    _all_cams, visible_cams = await _visible_tenant_camera_ids(db, user)
    cached = await _read_redis_json(VOI_SCHEDULE_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **_filter_voi_snapshot(cached, visible_cams)}
    local_snap = get_default_voi_scheduler().snapshot()
    return {"source": "local_scheduler", **_filter_voi_snapshot(local_snap, visible_cams)}


@router.get("/nvml")
async def get_gpu_nvml_pid(
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return 1 Hz NVML GPU thermal/power probe and anti-windup PID budget (platform admin only)."""
    require_platform_admin(user)
    cached = await _read_redis_json(NVML_PID_REDIS_KEY)
    if isinstance(cached, dict):
        return {"source": "redis", **cached}
    gov = get_default_nvml_governor()
    state = gov.last_state
    if state is not None:
        return {"source": "local_governor", **state.to_dict()}
    probe = probe_nvidia_gpu(gov.device_index)
    return {
        "source": "local_governor",
        "temp_c": probe.temp_c,
        "power_w": probe.power_w,
        "vram_used_mb": probe.vram_used_mb,
        "vram_total_mb": probe.vram_total_mb,
        "probe_source": probe.source,
        "setpoint_c": gov.setpoint_c,
        "cutoff_c": gov.cutoff_c,
        "error_c": 0.0,
        "integral_c_s": 0.0,
        "derivative_c_per_s": 0.0,
        "budget_ms": gov.max_budget_ms,
        "max_budget_ms": gov.max_budget_ms,
        "emergency_floor_ms": gov.emergency_floor_ms,
        "encode_fps_scale": 1.0,
        "tier": "nominal",
        "emergency_cutoff": False,
        "updated_at": time.time(),
    }


@router.get("/export-voi-trajectories")
async def export_voi_trajectories(
    request: Request,
    limit: int = Query(512, ge=1, le=4096),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Export strictly non-biometric VoI scheduling tuples for custom bandit training (strict owner)."""
    require_footage_owner(user)
    require_strict_owner(user)

    tenant_cam_ids, _ = await _visible_tenant_camera_ids(db, user)
    tenant_count = int((await db.scalar(select(func.count(Tenant.id)))) or 1)
    single_tenant = tenant_count <= 1

    rows: list[dict[str, float | int]] = []
    tenant_cached = await _read_redis_json(f"{VOI_TRAJECTORIES_REDIS_KEY}:{user.tenant_id}")
    if isinstance(tenant_cached, list):
        for item in tenant_cached:
            clean = _sanitize_trajectory_row(item)
            if clean is not None:
                rows.append(clean)

    if not rows:
        cached = await _read_redis_json(VOI_TRAJECTORIES_REDIS_KEY)
        if isinstance(cached, list):
            for item in cached:
                if not _row_belongs_to_tenant(
                    item,
                    tenant_id=user.tenant_id,
                    tenant_cam_ids=tenant_cam_ids,
                    single_tenant_appliance=single_tenant,
                ):
                    continue
                clean = _sanitize_trajectory_row(item)
                if clean is not None:
                    rows.append(clean)

    if not rows:
        for item in get_default_voi_scheduler().export_trajectories(limit=limit):
            if not _row_belongs_to_tenant(
                item,
                tenant_id=user.tenant_id,
                tenant_cam_ids=tenant_cam_ids,
                single_tenant_appliance=single_tenant,
            ):
                continue
            clean = _sanitize_trajectory_row(item)
            if clean is not None:
                rows.append(clean)

    rows = rows[-limit:]
    audit_payload = {"count": len(rows), "limit": limit}
    await log_audit(
        db,
        user.tenant_id,
        user.id,
        action="gpu.voi_trajectories_exported",
        resource_type="gpu_runtime",
        details=audit_payload,
        ip_address=request.client.host if request.client else None,
    )
    await global_merkle_engine.append_block(
        db,
        tenant_id=user.tenant_id,
        action="gpu.voi_trajectories_exported",
        payload=audit_payload,
        actor_id=user.id,
        commit=False,
    )
    await db.commit()

    return {
        "schema_version": 1,
        "fields": list(TRAJECTORY_FIELDS),
        "biometric_fields_present": False,
        "count": len(rows),
        "trajectories": rows,
    }
