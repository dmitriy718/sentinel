"""Parking lot API — spot status and summary."""

from __future__ import annotations

import json
import logging

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from sentinel.api.deps import get_current_user, require_ready_capability
from sentinel.config import load_config
from sentinel.models.user import User

logger = logging.getLogger("sentinel.api.parking")

parking_capability = require_ready_capability("parking")

router = APIRouter(
    prefix="/api/parking",
    tags=["parking"],
    dependencies=[Depends(parking_capability)],
)

class ParkingSpotStatus(BaseModel):
    zone_id: int
    status: str  # empty, occupied, unverified, waiting
    is_occupied: bool
    person_verified: bool


class ParkingSummary(BaseModel):
    total_spots: int
    occupied: int
    available: int
    verified: int
    unverified: int


async def _read_parking_spots(tenant_id: int) -> list[ParkingSpotStatus]:
    """Read all parking spot data from the ``sentinel:parking`` Redis hash.

    The pipeline and demo mode store each spot as a hash field keyed by
    zone_id (as string), with a JSON value containing ``status``,
    ``is_occupied``, and ``person_verified``.

    Returns an empty list when Redis is unavailable or no spots exist.
    """
    try:
        config = load_config()
        r = redis_async.Redis.from_url(
            config.redis.url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        try:
            all_spots = await r.hgetall(
                f"sentinel:tenant:{tenant_id}:parking"
            )
        finally:
            await r.aclose()

        spots: list[ParkingSpotStatus] = []
        for zone_id_bytes, value_bytes in all_spots.items():
            zone_id = int(zone_id_bytes)
            data = json.loads(value_bytes)
            spots.append(ParkingSpotStatus(
                zone_id=zone_id,
                status=data.get("status", "empty"),
                is_occupied=data.get("is_occupied", False),
                person_verified=data.get("person_verified", False),
            ))

        # Sort by zone_id for consistent ordering
        spots.sort(key=lambda s: s.zone_id)
        return spots
    except Exception:
        logger.debug("Redis unavailable for parking status, returning empty", exc_info=True)
        return []


@router.get("/status", response_model=list[ParkingSpotStatus])
async def get_parking_status(
    user: User = Depends(get_current_user),
):
    """Get current status of all parking spots.

    Reads from the ``sentinel:parking`` Redis hash where the inference
    pipeline publishes parking occupancy state.
    """
    return await _read_parking_spots(user.tenant_id)


@router.get("/summary", response_model=ParkingSummary)
async def get_parking_summary(
    user: User = Depends(get_current_user),
):
    """Get parking lot summary counts.

    Reads spot data from Redis and computes aggregate totals.
    Returns all-zero summary when no spots are configured or Redis
    is unavailable.
    """
    spots = await _read_parking_spots(user.tenant_id)

    total = len(spots)
    occupied = sum(1 for s in spots if s.is_occupied)
    verified = sum(1 for s in spots if s.person_verified)
    unverified = sum(1 for s in spots if s.is_occupied and not s.person_verified)

    return ParkingSummary(
        total_spots=total,
        occupied=occupied,
        available=total - occupied,
        verified=verified,
        unverified=unverified,
    )
