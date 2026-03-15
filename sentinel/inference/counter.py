"""People counter — directional line-crossing with track deduplication."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from sentinel.inference.tracker import Track
from sentinel.inference.zones import line_crossing_direction

logger = logging.getLogger("sentinel.inference.counter")


class PeopleCounter:
    """Counts people entering/exiting by detecting line crossings.

    Uses entry_line zones and track IDs to count directional crossings.
    Each track is counted at most once per line to avoid double-counting.
    """

    def __init__(self, reset_hour: int = 8):
        """
        Args:
            reset_hour: Hour of day (0-23) to reset daily counters (default: 8am).
        """
        self.entered_today: int = 0
        self.exited_today: int = 0
        self.reset_hour = reset_hour
        self._counted_tracks: set[tuple[int, int]] = set()  # (track_id, zone_id)
        self._last_reset_date: str = ""
        self._lock = threading.Lock()

    @property
    def currently_inside(self) -> int:
        """Current number of people inside (entered - exited, min 0)."""
        return max(0, self.entered_today - self.exited_today)

    def check_daily_reset(self) -> None:
        """Reset counters if past the reset hour on a new day."""
        now = datetime.now(timezone.utc)
        today = now.strftime("%Y-%m-%d")

        if today != self._last_reset_date and now.hour >= self.reset_hour:
            with self._lock:
                self.entered_today = 0
                self.exited_today = 0
                self._counted_tracks.clear()
                self._last_reset_date = today
                logger.info("Daily counters reset")

    def process_tracks(
        self,
        tracks: list[Track],
        entry_lines: list[dict],
    ) -> list[dict]:
        """Check all tracks against all entry lines for crossings.

        Args:
            tracks: Active tracks from the tracker.
            entry_lines: List of zone dicts with zone_type="entry_line",
                         polygon=[[x1,y1],[x2,y2]] (two points = line).

        Returns:
            List of crossing events: [{"track_id": int, "zone_id": int, "direction": "in"|"out"}]
        """
        self.check_daily_reset()
        events = []

        for track in tracks:
            if track.class_name != "person":
                continue

            prev = track.prev_centroid
            curr = track.centroid
            if prev is None:
                continue

            for line_zone in entry_lines:
                zone_id = line_zone.get("id", 0)
                key = (track.track_id, zone_id)

                # Skip if this track already counted for this line
                if key in self._counted_tracks:
                    continue

                polygon = line_zone["polygon"]
                if len(polygon) < 2:
                    continue

                direction = line_crossing_direction(
                    prev, curr, polygon[0], polygon[1]
                )

                if direction is not None:
                    with self._lock:
                        self._counted_tracks.add(key)
                        if direction == "in":
                            self.entered_today += 1
                        else:
                            self.exited_today += 1

                    events.append({
                        "track_id": track.track_id,
                        "zone_id": zone_id,
                        "direction": direction,
                    })
                    logger.info(
                        f"Person {track.track_id} crossed line {zone_id}: "
                        f"{direction} (total: in={self.entered_today}, "
                        f"out={self.exited_today}, inside={self.currently_inside})"
                    )

        return events

    def get_counts(self) -> dict:
        """Return current counter state."""
        return {
            "entered_today": self.entered_today,
            "exited_today": self.exited_today,
            "currently_inside": self.currently_inside,
        }
