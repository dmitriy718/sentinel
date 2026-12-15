"""Read-only live inference trace for a camera the caller's tenant owns."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Literal

import redis as redis_lib
import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.faces.live import FACE_STATUS_KEY
from sentinel.inference.gpu import STATUS_KEY, read_status
from sentinel.inference.trace import read_trace
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services.live_identity import present_trace_entries

router = APIRouter(prefix="/api/inference", tags=["inference"])

_STREAM_ID = r"^\d{1,20}-\d{1,20}$"
_PATTERNS_STATUS_KEY = "sentinel:patterns:status"
_PATTERNS_MAX_AGE_S = 120.0


async def _check_pattern_stage_available(redis_url: str, patterns_enabled: bool) -> bool:
    """Probe ``sentinel:patterns:status`` in Redis with a strict 0.2s timeout."""
    if not patterns_enabled:
        return False
    r = redis_async.Redis.from_url(
        redis_url, socket_connect_timeout=0.2, socket_timeout=0.2
    )
    try:
        raw = await asyncio.wait_for(r.get(_PATTERNS_STATUS_KEY), timeout=0.2)
    except Exception:
        return False
    finally:
        try:
            await r.aclose()
        except Exception:
            pass
    if not raw:
        return False
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    ts = payload.get("updated_at") if "updated_at" in payload else payload.get("ts")
    if isinstance(ts, (int, float)) and (time.time() - float(ts) > _PATTERNS_MAX_AGE_S):
        return False
    if "running" in payload:
        return bool(payload["running"])
    return str(payload.get("state") or "") == "running"


@router.get("/trace/{camera_id}")
async def get_inference_trace(
    camera_id: int,
    after: str | None = Query(None, pattern=_STREAM_ID),
    limit: int = Query(200, ge=1, le=500),
    mode: Literal["guard", "analyst", "cinematic"] = Query("guard"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Return what the models reported for this camera, newest entries after ``after``.

    Entries are metadata only (classes, confidences, track ids, rule outcomes);
    they never contain pixels or biometric templates. Identity names appear
    only for owner/admin callers in Analyst mode; others see "Known"/"New".
    """
    owned = await session.execute(
        select(Camera.id).where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if owned.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    config = load_config()
    client = redis_lib.Redis.from_url(config.redis.url, socket_timeout=2, socket_connect_timeout=2)
    try:
        entries = await asyncio.to_thread(read_trace, client, camera_id, after=after, limit=limit)
        status = read_status(await asyncio.to_thread(client.get, STATUS_KEY))
        face_status = read_status(await asyncio.to_thread(client.get, FACE_STATUS_KEY)) or {}
    except redis_lib.RedisError as exc:
        raise HTTPException(status_code=503, detail="Inference trace is unavailable") from exc
    finally:
        client.close()

    pattern_available = await _check_pattern_stage_available(
        config.redis.url, config.patterns.enabled
    )

    entries = await present_trace_entries(
        entries, tenant_id=user.tenant_id, role=user.role, mode=mode, session=session
    )
    gpu = (status or {}).get("gpu") or {}
    return {
        "camera_id": camera_id,
        "entries": entries,
        "cursor": entries[-1]["id"] if entries else after,
        "inference": {
            "state": (status or {}).get("state", "unknown"),
            "device": gpu.get("name"),
        },
        "models": [
            {"stage": "detect", "name": config.inference.model_name, "available": True},
            {
                "stage": "face",
                "name": "face detection" if face_status.get("available") else "face recognition",
                "available": bool(face_status.get("available"))
                and camera_id in (face_status.get("open_cameras") or []),
            },
            {
                "stage": "pattern",
                "name": "precursor patterns",
                "available": pattern_available,
            },
        ],
    }
