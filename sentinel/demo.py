"""Demo mode — simulates AI events for sales presentations.

Generates scripted detection events on a loop:
- Zone intrusions, people counting, parking transitions, theft alerts
- Publishes to the same Redis channels as the real pipeline
- Dashboard shows live updates as if real cameras were running

Toggle via: POST /api/admin/demo/start and /api/admin/demo/stop
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import redis as redis_lib

from sentinel.config import load_config

logger = logging.getLogger("sentinel.demo")

# Demo event timeline (seconds from start)
DEMO_SCRIPT = [
    {"t": 3, "type": "intrusion", "severity": "high", "class": "person", "conf": 0.92,
     "desc": "Person enters restricted zone"},
    {"t": 8, "type": "entry", "direction": "in", "desc": "Customer enters store"},
    {"t": 12, "type": "entry", "direction": "in", "desc": "Second customer enters"},
    {"t": 18, "type": "parking_arrive", "spot": 1, "desc": "Vehicle parks in spot 1"},
    {"t": 25, "type": "parking_arrive", "spot": 2, "desc": "Vehicle parks in spot 2"},
    {"t": 35, "type": "parking_verified", "spot": 1, "desc": "Person from spot 1 enters business"},
    {"t": 45, "type": "loiter", "severity": "medium", "class": "person", "conf": 0.78,
     "desc": "Person loitering near entrance (60s)"},
    {"t": 55, "type": "entry", "direction": "out", "desc": "Customer exits store"},
    {"t": 65, "type": "parking_arrive", "spot": 3, "desc": "Vehicle parks in spot 3"},
    {"t": 75, "type": "theft", "severity": "high", "class": "person", "conf": 0.85,
     "desc": "Suspected theft — person near merchandise exits without checkout"},
    {"t": 90, "type": "entry", "direction": "in", "desc": "New customer enters"},
    {"t": 100, "type": "parking_leave", "spot": 2, "desc": "Vehicle leaves spot 2"},
    {"t": 120, "type": "intrusion", "severity": "high", "class": "person", "conf": 0.88,
     "desc": "After-hours zone intrusion detected"},
    {"t": 140, "type": "entry", "direction": "out", "desc": "Last customer exits"},
    {"t": 160, "type": "weapon", "severity": "critical", "class": "knife", "conf": 0.91,
     "desc": "CRITICAL: Weapon detected"},
]

DEMO_CYCLE_S = 180  # 3 minutes per cycle, then reset


class DemoMode:
    """Runs a scripted demo loop publishing events to Redis."""

    def __init__(self):
        self._running = False
        self._thread: threading.Thread | None = None
        self._people_in = 0
        self._people_out = 0
        config = load_config()
        self._redis = redis_lib.Redis.from_url(config.redis.url)

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._redis.set("sentinel:demo_mode", "1")
        logger.info("Demo mode started")

    def stop(self) -> None:
        self._running = False
        self._redis.delete("sentinel:demo_mode")
        if self._thread:
            self._thread.join(timeout=5)
        logger.info("Demo mode stopped")

    def _loop(self) -> None:
        while self._running:
            self._run_cycle()

    def _run_cycle(self) -> None:
        """Run one demo cycle through the scripted events."""
        self._people_in = 0
        self._people_out = 0
        start_time = time.monotonic()

        # Generate a synthetic camera frame (dark with "DEMO" overlay)
        self._publish_demo_frame()

        event_idx = 0
        while self._running and event_idx < len(DEMO_SCRIPT):
            elapsed = time.monotonic() - start_time
            event = DEMO_SCRIPT[event_idx]

            if elapsed >= event["t"]:
                self._execute_event(event)
                event_idx += 1

            # Keep publishing demo frames
            self._publish_demo_frame()
            time.sleep(0.1)

        # Wait for cycle to complete
        while self._running:
            elapsed = time.monotonic() - start_time
            if elapsed >= DEMO_CYCLE_S:
                break
            self._publish_demo_frame()
            time.sleep(0.1)

    def _execute_event(self, event: dict) -> None:
        """Execute a scripted demo event."""
        event_type = event["type"]
        logger.info(f"Demo event: {event['desc']}")

        if event_type in ("intrusion", "loiter", "theft", "weapon"):
            alert_data = {
                "tenant_id": 1,
                "camera_id": 1,
                "zone_id": 1,
                "alert_type": event_type,
                "severity": event["severity"],
                "confidence": event["conf"],
                "class_name": event["class"],
                "bbox": {"x1": 200, "y1": 150, "x2": 400, "y2": 450},
                "clip_path": None,
                "thumbnail_path": None,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "demo": True,
            }
            self._redis.publish("sentinel:alerts", json.dumps(alert_data))

        elif event_type == "entry":
            if event["direction"] == "in":
                self._people_in += 1
            else:
                self._people_out += 1

            count_data = {
                "entered_today": self._people_in,
                "exited_today": self._people_out,
                "currently_inside": max(0, self._people_in - self._people_out),
            }
            self._redis.set("sentinel:people_count:1", json.dumps(count_data), ex=300)

        elif event_type == "parking_arrive":
            spot = event["spot"]
            self._redis.hset("sentinel:parking", str(spot), json.dumps({
                "status": "waiting", "is_occupied": True, "person_verified": False,
            }))

        elif event_type == "parking_verified":
            spot = event["spot"]
            self._redis.hset("sentinel:parking", str(spot), json.dumps({
                "status": "occupied", "is_occupied": True, "person_verified": True,
            }))

        elif event_type == "parking_leave":
            spot = event["spot"]
            self._redis.hset("sentinel:parking", str(spot), json.dumps({
                "status": "empty", "is_occupied": False, "person_verified": False,
            }))

        # Publish health data
        self._redis.set("sentinel:health", json.dumps({
            "cpu_percent": 35.0,
            "memory_percent": 45.0,
            "memory_used_mb": 3400,
            "disk_percent": 9.0,
            "disk_used_gb": 37.0,
            "gpu_temp_c": 52.0,
            "cpu_temp_c": 48.0,
            "uptime_seconds": 86400,
            "safe_mode": False,
        }), ex=30)

    def _publish_demo_frame(self) -> None:
        """Publish a synthetic demo frame to Redis."""
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        frame[:] = (30, 30, 40)  # dark background

        # Add "DEMO MODE" text
        cv2.putText(frame, "DEMO MODE", (180, 240),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 180, 255), 2)
        cv2.putText(frame, "Sentinel AI", (210, 280),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (100, 100, 120), 1)

        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        cv2.putText(frame, ts, (270, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (80, 80, 80), 1)

        # People count overlay
        inside = max(0, self._people_in - self._people_out)
        cv2.putText(frame, f"Inside: {inside}", (20, 460),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 100), 1)

        _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
        self._redis.set("sentinel:frame:1", buf.tobytes(), ex=5)


# Singleton
_demo_instance: DemoMode | None = None


def get_demo() -> DemoMode:
    global _demo_instance
    if _demo_instance is None:
        _demo_instance = DemoMode()
    return _demo_instance
