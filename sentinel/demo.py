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
import redis as redis_lib

from sentinel.config import load_config
from sentinel.utils.transient_redis import get_transient_redis, legacy_frame_key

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

    def __init__(self, tenant_id: int, camera_id: int):
        self._running = False
        self._thread: threading.Thread | None = None
        self._people_in = 0
        self._people_out = 0
        self.tenant_id = tenant_id
        self.camera_id = camera_id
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
        self._redis.set(
            f"sentinel:tenant:{self.tenant_id}:demo:{self.camera_id}",
            "1",
        )
        logger.info("Demo mode started")

    def stop(self) -> None:
        self._running = False
        self._redis.delete(
            f"sentinel:tenant:{self.tenant_id}:demo:{self.camera_id}"
        )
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
                "source_event_id": uuid.uuid4().hex,
                "tenant_id": self.tenant_id,
                "camera_id": self.camera_id,
                "zone_id": None,
                "alert_type": event_type,
                "severity": event["severity"],
                "confidence": event["conf"],
                "class_name": event["class"],
                "bbox": {"x1": 200, "y1": 150, "x2": 400, "y2": 450},
                "clip_path": None,
                "thumbnail_path": None,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "simulation": True,
            }
            self._redis.xadd(
                "sentinel:alerts",
                {"payload": json.dumps(alert_data)},
                maxlen=10_000,
                approximate=True,
            )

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
            self._redis.set(
                f"sentinel:tenant:{self.tenant_id}:people_count:{self.camera_id}",
                json.dumps(count_data),
                ex=300,
            )

        elif event_type == "parking_arrive":
            spot = event["spot"]
            self._redis.hset(
                f"sentinel:tenant:{self.tenant_id}:parking", str(spot), json.dumps({
                "status": "waiting", "is_occupied": True, "person_verified": False,
                }),
            )

        elif event_type == "parking_verified":
            spot = event["spot"]
            self._redis.hset(
                f"sentinel:tenant:{self.tenant_id}:parking", str(spot), json.dumps({
                "status": "occupied", "is_occupied": True, "person_verified": True,
                }),
            )

        elif event_type == "parking_leave":
            spot = event["spot"]
            self._redis.hset(
                f"sentinel:tenant:{self.tenant_id}:parking", str(spot), json.dumps({
                "status": "empty", "is_occupied": False, "person_verified": False,
                }),
            )

    def _publish_demo_frame(self) -> None:
        """Publish a dependency-free simulated frame for the core image."""
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        inside = max(0, self._people_in - self._people_out)
        frame = f"""<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480">
<rect width="640" height="480" fill="#14141e"/>
<rect x="24" y="24" width="592" height="432" rx="18" fill="none" stroke="#334155"/>
<text x="320" y="220" text-anchor="middle" fill="#f59e0b" font-family="sans-serif" font-size="42" font-weight="700">DEMO MODE</text>
<text x="320" y="265" text-anchor="middle" fill="#94a3b8" font-family="sans-serif" font-size="24">Sentinel AI · Simulated feed</text>
<text x="320" y="42" text-anchor="middle" fill="#64748b" font-family="monospace" font-size="16">{ts} UTC</text>
<text x="48" y="430" fill="#34d399" font-family="sans-serif" font-size="20">Inside: {inside}</text>
</svg>""".encode("utf-8")
        try:
            client = get_transient_redis()
            try:
                client.set(legacy_frame_key(self.camera_id), frame, ex=5)
            finally:
                client.close()
        except redis_lib.RedisError:
            # Frames live only in redis-transient; without it the demo still
            # produces its events, just no simulated still.
            pass


# Singleton
_demo_instances: dict[tuple[int, int], DemoMode] = {}


def get_demo(tenant_id: int, camera_id: int) -> DemoMode:
    """Return an isolated demo for one authorized tenant camera."""
    key = (tenant_id, camera_id)
    if key not in _demo_instances:
        _demo_instances[key] = DemoMode(tenant_id, camera_id)
    return _demo_instances[key]
