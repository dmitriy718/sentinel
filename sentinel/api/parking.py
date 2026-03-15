"""Parking lot API — spot status and summary."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from sentinel.api.deps import get_current_user
from sentinel.models.user import User

router = APIRouter(prefix="/api/parking", tags=["parking"])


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


@router.get("/status", response_model=list[ParkingSpotStatus])
async def get_parking_status(
    user: User = Depends(get_current_user),
):
    """Get current status of all parking spots.

    Note: In production, reads from the parking manager via Redis.
    Returns empty list until pipeline is connected.
    """
    # TODO: Read from Redis where pipeline publishes parking state
    return []


@router.get("/summary", response_model=ParkingSummary)
async def get_parking_summary(
    user: User = Depends(get_current_user),
):
    """Get parking lot summary counts."""
    # TODO: Read from Redis
    return ParkingSummary(
        total_spots=0,
        occupied=0,
        available=0,
        verified=0,
        unverified=0,
    )
