"""Adaptive sensitivity — learns normal activity patterns per camera.

After 7+ days of operation, builds a baseline of hourly detection counts.
Alerts during "normal" high-activity periods get downgraded in severity.
Alerts during unusual low-activity periods get upgraded.
"""

from __future__ import annotations

import json
import logging
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("sentinel.inference.adaptive")

MIN_DAYS_FOR_BASELINE = 7
ROLLING_WINDOW_WEEKS = 4


class ActivityBaseline:
    """Tracks and learns normal activity patterns per camera.

    Stores hourly detection counts per day-of-week per camera.
    After MIN_DAYS_FOR_BASELINE days, provides baseline comparisons.

    Data structure:
        baseline[camera_id][day_of_week][hour] = {
            "mean": float,
            "std": float,
            "samples": int,
        }
    """

    def __init__(self, data_dir: str = "/mnt/sentinel-data"):
        self.data_dir = Path(data_dir)
        self._baseline_path = self.data_dir / "analytics" / "activity_baseline.json"
        self._history: dict[int, dict[int, dict[int, list[int]]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(list))
        )
        # history[camera_id][day_of_week][hour] = [count1, count2, ...]
        self._current_counts: dict[tuple[int, int, int], int] = defaultdict(int)
        # (camera_id, day_of_week, hour) -> count for current period
        self._baseline: dict[int, dict[int, dict[int, dict]]] = {}
        self._load()

    def _load(self) -> None:
        """Load saved baseline from disk."""
        if self._baseline_path.exists():
            try:
                data = json.loads(self._baseline_path.read_text())
                # Convert string keys back to ints
                for cam_str, days in data.get("baseline", {}).items():
                    cam_id = int(cam_str)
                    self._baseline[cam_id] = {}
                    for day_str, hours in days.items():
                        day = int(day_str)
                        self._baseline[cam_id][day] = {}
                        for hour_str, stats in hours.items():
                            self._baseline[cam_id][day][int(hour_str)] = stats

                for cam_str, days in data.get("history", {}).items():
                    cam_id = int(cam_str)
                    for day_str, hours in days.items():
                        day = int(day_str)
                        for hour_str, counts in hours.items():
                            self._history[cam_id][day][int(hour_str)] = counts

                logger.info(f"Loaded baseline for {len(self._baseline)} cameras")
            except Exception as e:
                logger.warning(f"Failed to load baseline: {e}")

    def save(self) -> None:
        """Save baseline to disk."""
        self._baseline_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "baseline": {
                str(cam): {
                    str(day): {
                        str(hour): stats
                        for hour, stats in hours.items()
                    }
                    for day, hours in days.items()
                }
                for cam, days in self._baseline.items()
            },
            "history": {
                str(cam): {
                    str(day): {
                        str(hour): counts[-ROLLING_WINDOW_WEEKS:]
                        for hour, counts in hours.items()
                    }
                    for day, hours in days.items()
                }
                for cam, days in self._history.items()
            },
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._baseline_path.write_text(json.dumps(data, indent=2))

    def record_detection(self, camera_id: int) -> None:
        """Record a detection for the current hour."""
        now = datetime.now(timezone.utc)
        key = (camera_id, now.weekday(), now.hour)
        self._current_counts[key] += 1

    def flush_hourly_counts(self) -> None:
        """Flush current hour's counts into history and recalculate baseline.

        Call this at the end of each hour (e.g., from the watchdog).
        """
        for (cam_id, day, hour), count in self._current_counts.items():
            self._history[cam_id][day][hour].append(count)
            # Keep only the last N weeks
            if len(self._history[cam_id][day][hour]) > ROLLING_WINDOW_WEEKS:
                self._history[cam_id][day][hour] = \
                    self._history[cam_id][day][hour][-ROLLING_WINDOW_WEEKS:]

        self._current_counts.clear()
        self._recalculate_baseline()
        self.save()

    def _recalculate_baseline(self) -> None:
        """Recalculate mean and std for each camera/day/hour."""
        self._baseline.clear()

        for cam_id, days in self._history.items():
            self._baseline[cam_id] = {}
            for day, hours in days.items():
                self._baseline[cam_id][day] = {}
                for hour, counts in hours.items():
                    if len(counts) < MIN_DAYS_FOR_BASELINE:
                        continue

                    mean = sum(counts) / len(counts)
                    variance = sum((x - mean) ** 2 for x in counts) / len(counts)
                    std = math.sqrt(variance)

                    self._baseline[cam_id][day][hour] = {
                        "mean": round(mean, 1),
                        "std": round(std, 1),
                        "samples": len(counts),
                    }

    def has_baseline(self, camera_id: int) -> bool:
        """Check if enough data exists for a baseline."""
        if camera_id not in self._baseline:
            return False
        for day, hours in self._baseline[camera_id].items():
            if len(hours) > 0:
                return True
        return False

    def get_activity_level(self, camera_id: int) -> str | None:
        """Get current activity level relative to baseline.

        Returns:
            "normal" — within 1 std of mean
            "quiet" — below 1 std (unusually quiet)
            "busy" — above 1 std (unusually busy)
            "anomaly" — above 2 std (significant deviation)
            None — no baseline available
        """
        if not self.has_baseline(camera_id):
            return None

        now = datetime.now(timezone.utc)
        day = now.weekday()
        hour = now.hour

        stats = self._baseline.get(camera_id, {}).get(day, {}).get(hour)
        if stats is None:
            return None

        current = self._current_counts.get((camera_id, day, hour), 0)
        mean = stats["mean"]
        std = max(stats["std"], 1.0)  # avoid division by zero

        z_score = (current - mean) / std

        if z_score > 2.0:
            return "anomaly"
        elif z_score > 1.0:
            return "busy"
        elif z_score < -1.0:
            return "quiet"
        else:
            return "normal"

    def adjust_severity(self, camera_id: int, base_severity: str) -> str:
        """Adjust alert severity based on current activity level.

        - During "normal" busy periods: downgrade medium→low
        - During "quiet" periods: upgrade medium→high
        - During "anomaly": upgrade everything one level

        Args:
            camera_id: Camera ID.
            base_severity: Original severity from alert engine.

        Returns:
            Adjusted severity.
        """
        level = self.get_activity_level(camera_id)
        if level is None:
            return base_severity

        severity_order = ["info", "low", "medium", "high", "critical"]

        try:
            idx = severity_order.index(base_severity)
        except ValueError:
            return base_severity

        if level == "normal" and base_severity == "medium":
            return "low"  # downgrade during expected busy times
        elif level == "quiet" and base_severity == "medium":
            return "high"  # upgrade during unusually quiet times
        elif level == "anomaly" and idx < len(severity_order) - 1:
            return severity_order[idx + 1]  # upgrade one level

        return base_severity

    def get_baseline_summary(self, camera_id: int) -> dict:
        """Get human-readable baseline summary for a camera."""
        if not self.has_baseline(camera_id):
            return {"status": "insufficient_data", "camera_id": camera_id}

        summary = {
            "status": "active",
            "camera_id": camera_id,
            "days_of_week": {},
        }

        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for day, hours in self._baseline.get(camera_id, {}).items():
            peak_hour = max(hours.items(), key=lambda x: x[1]["mean"]) if hours else None
            summary["days_of_week"][day_names[day]] = {
                "hours_tracked": len(hours),
                "peak_hour": peak_hour[0] if peak_hour else None,
                "peak_avg_detections": peak_hour[1]["mean"] if peak_hour else 0,
            }

        return summary
