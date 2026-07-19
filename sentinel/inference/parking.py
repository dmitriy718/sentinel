"""Parking lot intelligence — spot occupancy and person verification."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from sentinel.inference.tracker import Track
from sentinel.inference.zones import point_in_polygon

logger = logging.getLogger("sentinel.inference.parking")

VEHICLE_CLASSES = {"car", "truck", "bus", "motorcycle"}


@dataclass
class ParkingSpot:
    """State of a single parking spot."""

    zone_id: int
    polygon: list[list[float]]
    is_occupied: bool = False
    vehicle_detected_at: float | None = None
    person_verified: bool = False
    person_verified_at: float | None = None
    occupying_track_id: int | None = None


class ParkingManager:
    """Tracks parking spot occupancy and person verification.

    For each parking_spot zone:
    - Detects vehicle presence via IoU/centroid overlap with spot polygon
    - Tracks whether a person exits the vehicle and moves toward the
      business entrance (entry_line zone)
    - Reports: occupied (red), empty (green), unverified (yellow)
    """

    def __init__(self, verification_timeout_s: float = 300.0):
        """
        Args:
            verification_timeout_s: Seconds to wait for person verification
                before flagging as unverified (default: 5 minutes).
        """
        self.spots: dict[int, ParkingSpot] = {}
        self.verification_timeout_s = verification_timeout_s
        self._person_near_vehicle: dict[int, int] = {}  # track_id -> zone_id

    def configure_spots(self, zones: list[dict]) -> None:
        """Load parking spot zones from config.

        Args:
            zones: List of zone dicts with zone_type="parking_spot".
        """
        for zone in zones:
            if zone.get("zone_type") == "parking_spot":
                zone_id = zone["id"]
                self.spots[zone_id] = ParkingSpot(
                    zone_id=zone_id,
                    polygon=zone["polygon"],
                )

    def update(self, tracks: list[Track]) -> list[dict]:
        """Update parking state with current frame tracks.

        Returns list of state change events.
        """
        now = time.monotonic()
        events = []

        # Check each spot for vehicle occupancy
        for zone_id, spot in self.spots.items():
            vehicle_in_spot = False

            for track in tracks:
                if track.class_name not in VEHICLE_CLASSES:
                    continue

                cx, cy = track.centroid
                if point_in_polygon(cx, cy, spot.polygon):
                    vehicle_in_spot = True

                    if not spot.is_occupied:
                        # Vehicle just arrived
                        spot.is_occupied = True
                        spot.vehicle_detected_at = now
                        spot.person_verified = False
                        spot.person_verified_at = None
                        spot.occupying_track_id = track.track_id
                        events.append({
                            "zone_id": zone_id,
                            "event": "vehicle_arrived",
                            "track_id": track.track_id,
                        })
                        logger.info(f"Spot {zone_id}: vehicle arrived (track {track.track_id})")
                    break

            if not vehicle_in_spot and spot.is_occupied:
                # Vehicle left
                spot.is_occupied = False
                spot.vehicle_detected_at = None
                spot.person_verified = False
                spot.person_verified_at = None
                spot.occupying_track_id = None
                events.append({
                    "zone_id": zone_id,
                    "event": "vehicle_left",
                })
                logger.info(f"Spot {zone_id}: vehicle left")

        # Check for person verification
        # A person near an occupied spot who then moves away = verified
        for track in tracks:
            if track.class_name != "person":
                continue

            cx, cy = track.centroid
            for zone_id, spot in self.spots.items():
                if not spot.is_occupied or spot.person_verified:
                    continue

                if point_in_polygon(cx, cy, spot.polygon):
                    # Person detected near/in the parking spot
                    self._person_near_vehicle[track.track_id] = zone_id
                elif track.track_id in self._person_near_vehicle:
                    # Person was near spot and has now moved away
                    prev_zone = self._person_near_vehicle.pop(track.track_id)
                    if prev_zone in self.spots and self.spots[prev_zone].is_occupied:
                        self.spots[prev_zone].person_verified = True
                        self.spots[prev_zone].person_verified_at = now
                        events.append({
                            "zone_id": prev_zone,
                            "event": "person_verified",
                            "track_id": track.track_id,
                        })
                        logger.info(f"Spot {prev_zone}: person verified (track {track.track_id})")

        return events

    def get_status(self) -> list[dict]:
        """Get current status of all parking spots."""
        now = time.monotonic()
        result = []

        for zone_id, spot in self.spots.items():
            if not spot.is_occupied:
                status = "empty"
            elif spot.person_verified:
                status = "occupied"
            else:
                # Check if verification timeout has passed
                detected_at = spot.vehicle_detected_at
                elapsed = now - detected_at if detected_at is not None else 0.0
                if elapsed >= self.verification_timeout_s:
                    status = "unverified"
                else:
                    status = "waiting"

            result.append({
                "zone_id": zone_id,
                "status": status,
                "is_occupied": spot.is_occupied,
                "person_verified": spot.person_verified,
            })

        return result

    def get_summary(self) -> dict:
        """Get summary counts."""
        status = self.get_status()
        total = len(status)
        occupied = sum(1 for s in status if s["is_occupied"])
        verified = sum(1 for s in status if s["person_verified"])
        unverified = sum(1 for s in status if s["status"] == "unverified")

        return {
            "total_spots": total,
            "occupied": occupied,
            "available": total - occupied,
            "verified": verified,
            "unverified": unverified,
        }
