"""Read-only live inference trace for a camera the caller's tenant owns."""

from __future__ import annotations

import asyncio

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.inference.gpu import STATUS_KEY, read_status
from sentinel.inference.trace import read_trace
from sentinel.models.camera import Camera
from sentinel.models.user import User

router = APIRouter(prefix="/api/inference", tags=["inference"])

_STREAM_ID = r"^\d{1,20}-\d{1,20}$"


@router.get("/trace/{camera_id}")
async def get_inference_trace(
    camera_id: int,
    after: str | None = Query(None, pattern=_STREAM_ID),
    limit: int = Query(200, ge=1, le=500),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Return what the models reported for this camera, newest entries after ``after``.

    Entries are metadata only (classes, confidences, track ids, rule outcomes);
    they never contain pixels or biometric templates.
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
    except redis_lib.RedisError as exc:
        raise HTTPException(status_code=503, detail="Inference trace is unavailable") from exc
    finally:
        client.close()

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
            {"stage": "face", "name": "face recognition", "available": False},
            {"stage": "pattern", "name": "precursor patterns", "available": False},
        ],
    }
