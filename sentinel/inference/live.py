"""AI Vision live view: capture readers, live encoding, perception packets.

Video plane
    One :class:`CaptureReader` thread per camera reads continuously at the
    source rate and keeps only the newest frame in a lock-protected slot, so
    the inference loop never processes a stale frame and capture never builds
    a backlog. While a viewer is watching (a demand key exists on
    ``redis-transient``) the reader JPEG-encodes raw frames at source fps,
    within a global encode budget, and publishes them as
    ``16-byte header (seq u64, capture_ts f64) + JPEG``. With no viewers the
    only encode is the low-rate still used by setup previews.

Perception plane
    The inference loop publishes one compact JSON perception packet per
    inferred frame that references the frame's ``seq``/``capture_ts`` so the
    browser can draw boxes exactly in sync with the video.

Nothing here performs inference. JPEG encoding happens on the CPU, which is
not model inference; detection itself remains GPU-only.
"""

from __future__ import annotations

import json
import logging
import math
import struct
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sentinel.inference.zones import point_in_polygon
from sentinel.utils.network import redact_url_credentials
from sentinel.utils.transient_redis import (
    LIVE_STATS_KEY,
    legacy_frame_demand_key,
    legacy_frame_key,
    live_demand_key,
    live_meta_channel,
    live_video_channel,
    whep_demand_key,
)

logger = logging.getLogger("sentinel.inference.live")

FRAME_HEADER = struct.Struct("<Qd")  # seq (u64), capture_ts (f64, epoch seconds)
FRAME_HEADER_SIZE = FRAME_HEADER.size  # 16 bytes
QUALITY_LEVELS = (72, 55, 40)  # JPEG quality per adaptive level (0 = full)
MAX_PACKET_BYTES = 4096
LEGACY_FAST_INTERVAL_S = 0.2  # 5 fps still while someone watches a preview
LEGACY_IDLE_INTERVAL_S = 1.0  # snapshot freshness with nobody watching
# Velocity is capped so extrapolation over the 300 ms prediction window moves
# a box at most half its width.
EXTRAPOLATION_WINDOW_S = 0.3
MAX_EXTRAPOLATION_BOX_FRACTION = 0.5
_PACING_TOLERANCE = 0.85


def pack_frame(seq: int, capture_ts: float, jpeg: bytes) -> bytes:
    """Return the binary live frame: 16-byte header followed by the JPEG."""
    return FRAME_HEADER.pack(int(seq) & 0xFFFFFFFFFFFFFFFF, float(capture_ts)) + jpeg


def unpack_frame(data: bytes) -> tuple[int, float, bytes]:
    """Inverse of :func:`pack_frame`."""
    if len(data) < FRAME_HEADER_SIZE:
        raise ValueError("live frame is shorter than its header")
    seq, ts = FRAME_HEADER.unpack_from(data)
    return seq, ts, data[FRAME_HEADER_SIZE:]


@dataclass(frozen=True)
class LiveSettings:
    max_fps: int = 15
    max_side: int = 1280
    jpeg_quality: int = 72
    encode_budget_fps: int = 60

    @classmethod
    def from_config(cls, config) -> LiveSettings:
        streaming = config.streaming
        return cls(
            max_fps=streaming.live_max_fps,
            max_side=streaming.live_max_side,
            jpeg_quality=streaming.live_jpeg_quality,
            encode_budget_fps=streaming.live_encode_budget_fps,
        )

    def quality(self, level: int) -> int:
        if level <= 0:
            return self.jpeg_quality
        return min(self.jpeg_quality, QUALITY_LEVELS[min(level, len(QUALITY_LEVELS) - 1)])


@dataclass(frozen=True)
class CapturedFrame:
    frame: Any
    seq: int
    ts: float


class EncodeBudget:
    """Global live-encode budget shared by every reader in the process.

    Each encode of one quality variant counts once. The budget is split
    evenly across the variants currently being encoded, so fps degrades
    evenly across cameras instead of starving one of them.
    """

    def __init__(self, total_fps: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.total_fps = max(1.0, float(total_fps))
        self._clock = clock
        self._lock = threading.Lock()
        self._active: dict[int, tuple[int, float]] = {}

    def interval(self, camera_id: int, variants: int, max_fps: float) -> float:
        """Register ``camera_id`` as encoding and return its minimum encode interval."""
        now = self._clock()
        with self._lock:
            self._active[camera_id] = (max(1, variants), now)
            stale = [cid for cid, (_v, seen) in self._active.items() if now - seen > 2.0]
            for cid in stale:
                if cid != camera_id:
                    del self._active[cid]
            total_variants = sum(v for v, _seen in self._active.values())
        per_variant = self.total_fps / max(1, total_variants)
        fps = max(0.5, min(float(max_fps), per_variant))
        return 1.0 / fps

    def release(self, camera_id: int) -> None:
        with self._lock:
            self._active.pop(camera_id, None)

    def active_variants(self) -> int:
        with self._lock:
            return sum(v for v, _seen in self._active.values())


class LiveDemand:
    """Tracks which cameras have live viewers by polling demand keys.

    The API sets ``sentinel:live:{cam}:demand[:level]`` with a 5 s expiry and
    refreshes it every 2 s while viewers are connected. Polling happens in one
    background thread for all cameras; failures mean "no demand" so a missing
    ``redis-transient`` simply stops live encoding.
    """

    LEVELS = (0, 1, 2)

    def __init__(
        self,
        client_factory: Callable[[], Any],
        *,
        interval: float = 1.0,
    ) -> None:
        self._client_factory = client_factory
        self._client = None
        self._interval = interval
        self._lock = threading.Lock()
        self._cameras: set[int] = set()
        self._levels: dict[int, frozenset[int]] = {}
        self._legacy: set[int] = set()
        self._whep: set[int] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.errors = 0

    def register(self, camera_id: int) -> None:
        with self._lock:
            self._cameras.add(int(camera_id))

    def unregister(self, camera_id: int) -> None:
        with self._lock:
            self._cameras.discard(int(camera_id))
            self._levels.pop(int(camera_id), None)
            self._legacy.discard(int(camera_id))
            self._whep.discard(int(camera_id))

    def levels(self, camera_id: int) -> frozenset[int]:
        with self._lock:
            return self._levels.get(int(camera_id), frozenset())

    def watched(self, camera_id: int) -> bool:
        return bool(self.levels(camera_id))

    def whep_watched(self, camera_id: int) -> bool:
        with self._lock:
            cid = int(camera_id)
            return cid in self._whep or bool(self._levels.get(cid))

    def legacy_fast(self, camera_id: int) -> bool:
        with self._lock:
            return int(camera_id) in self._legacy

    def poll_once(self) -> None:
        with self._lock:
            cameras = sorted(self._cameras)
        if not cameras:
            return
        if self._client is None:
            self._client = self._client_factory()
        keys: list[str] = []
        for camera_id in cameras:
            keys.extend(live_demand_key(camera_id, level) for level in self.LEVELS)
            keys.append(legacy_frame_demand_key(camera_id))
            keys.append(whep_demand_key(camera_id))
        values = self._client.mget(keys)
        per_camera = len(self.LEVELS) + 2
        levels: dict[int, frozenset[int]] = {}
        legacy: set[int] = set()
        whep: set[int] = set()
        for index, camera_id in enumerate(cameras):
            chunk = values[index * per_camera : (index + 1) * per_camera]
            active = frozenset(
                level for level, value in zip(self.LEVELS, chunk[:-2], strict=True) if value
            )
            if active:
                levels[camera_id] = active
            if chunk[-2]:
                legacy.add(camera_id)
            if chunk[-1]:
                whep.add(camera_id)
        with self._lock:
            self._levels = levels
            self._legacy = legacy
            self._whep = whep

    def _clear(self) -> None:
        with self._lock:
            self._levels = {}
            self._legacy = set()
            self._whep = set()

    def _run(self) -> None:
        backoff = self._interval
        while not self._stop.is_set():
            try:
                self.poll_once()
                backoff = self._interval
            except Exception:
                self.errors += 1
                self._clear()
                self._client = None
                backoff = min(max(backoff * 2, self._interval), 5.0)
                logger.debug("Live demand poll failed; live encoding paused", exc_info=True)
            self._stop.wait(backoff)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="live-demand", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None


class TransientPublisher:
    """Best-effort writer to ``redis-transient`` with a short failure backoff."""

    def __init__(
        self,
        client_factory: Callable[[], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        backoff_s: float = 2.0,
    ) -> None:
        self._client_factory = client_factory
        self._client = None
        self._clock = clock
        self._backoff_s = backoff_s
        self._retry_at = 0.0
        self._lock = threading.Lock()
        self.errors = 0

    def available(self) -> bool:
        return self._clock() >= self._retry_at

    def _with_client(self, action: Callable[[Any], Any]) -> bool:
        if not self.available():
            return False
        try:
            with self._lock:
                if self._client is None:
                    self._client = self._client_factory()
                client = self._client
            action(client)
            return True
        except Exception:
            self.errors += 1
            with self._lock:
                self._client = None
            self._retry_at = self._clock() + self._backoff_s
            logger.debug("redis-transient write failed; retrying later", exc_info=True)
            return False

    def publish_frame(
        self,
        camera_id: int,
        variants: dict[int, bytes],
        legacy_jpeg: bytes | None,
    ) -> bool:
        def action(client) -> None:
            pipe = client.pipeline(transaction=False)
            for level, payload in variants.items():
                pipe.publish(live_video_channel(camera_id, level), payload)
            if legacy_jpeg is not None:
                pipe.set(legacy_frame_key(camera_id), legacy_jpeg, ex=5)
            pipe.execute()

        return self._with_client(action)

    def publish_meta(self, camera_id: int, payload: bytes) -> bool:
        return self._with_client(lambda client: client.publish(live_meta_channel(camera_id), payload))

    def write_stats(self, stats: dict[str, Any]) -> bool:
        payload = json.dumps(stats, separators=(",", ":"))
        return self._with_client(lambda client: client.set(LIVE_STATS_KEY, payload, ex=15))


def _resize_for_live(frame, max_side: int):
    import cv2

    height, width = frame.shape[:2]
    longest = max(height, width)
    if longest <= max_side:
        return frame
    scale = max_side / float(longest)
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def _encode_jpeg(frame, quality: int) -> bytes | None:
    import cv2

    ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        return None
    return buffer.tobytes()


class CaptureReader(threading.Thread):
    """Continuously read one camera, keeping only the newest frame.

    The reader owns reconnect/backoff. OpenCV open/read timeouts (5 s) are
    applied by :func:`sentinel.inference.capture.open_video_capture`, which
    also keeps the Jetson hardware-decode (nvv4l2) path.
    """

    def __init__(
        self,
        camera_id: int,
        source_uri: str,
        source_type: str,
        *,
        settings: LiveSettings | None = None,
        demand: LiveDemand | None = None,
        budget: EncodeBudget | None = None,
        publisher: TransientPublisher | None = None,
        open_capture: Callable[[str, str], Any] | None = None,
        wall_clock: Callable[[], float] = time.time,
        clock: Callable[[], float] = time.monotonic,
        encode: Callable[[Any, int], bytes | None] = _encode_jpeg,
        resize: Callable[[Any, int], Any] = _resize_for_live,
        initial_backoff_s: float = 1.0,
        max_backoff_s: float = 30.0,
        zero_copy_source: Any | None = None,
        on_annexb_packet: Callable[[bytes], Any] | None = None,
        gpu_bus: Any | None = None,
    ) -> None:
        super().__init__(name=f"camera-reader-{camera_id}", daemon=True)
        self.camera_id = int(camera_id)
        self.source_uri = source_uri
        self.source_type = source_type
        self.settings = settings or LiveSettings()
        self.demand = demand
        self.budget = budget
        self.publisher = publisher
        if open_capture is None:
            from sentinel.inference.capture import open_video_capture

            open_capture = open_video_capture
        self._open_capture = open_capture
        self._wall_clock = wall_clock
        self._clock = clock
        self._encode = encode
        self._resize = resize
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._zero_copy_source = zero_copy_source
        self._on_annexb_packet = on_annexb_packet
        self._gpu_bus = gpu_bus
        self._lock = threading.Lock()
        self._slot: CapturedFrame | None = None
        self._consumed_seq = 0
        self._seq = 0
        self._stop_event = threading.Event()
        self._paused = threading.Event()
        self._capture = None
        self._last_live_encode = float("-inf")
        self._last_legacy_encode = float("-inf")
        self._fps_window_start = clock()
        self._fps_window_frames = 0
        # Observability (read by stats()).
        self.connected = False
        self.source_fps = 0.0
        self.reader_drops = 0
        self.encode_ms = 0.0
        self.encoded_frames = 0
        self.publish_failures = 0
        self.last_frame_at: float | None = None

    # ── consumer API ──────────────────────────────────────────────────────
    def latest(self) -> CapturedFrame | None:
        with self._lock:
            return self._slot

    def take_new(self, after_seq: int) -> CapturedFrame | None:
        """Return the newest frame if it is newer than ``after_seq``, else None."""
        with self._lock:
            slot = self._slot
            if slot is None or slot.seq <= after_seq:
                return None
            self._consumed_seq = slot.seq
            return slot

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def stop(self) -> None:
        self._stop_event.set()

    def decode_telemetry(self) -> dict[str, Any]:
        """Return honest decode transfer telemetry for this reader."""
        if self._zero_copy_source is not None and hasattr(self._zero_copy_source, "stats"):
            return self._zero_copy_source.stats.to_dict()
        return {
            "frames_decoded": self._seq,
            "d2h_bytes_copied": 0,
            "h2d_bytes_copied": 0,
            "host_copies_count": 0,
            "zero_copy_frames": 0,
            "decode_mode": "host_copy_fallback",
            "backend_selected": "opencv_cpu",
            "zero_copy_active": False,
            "status_detail": "explicit_cpu_decode",
        }

    def stats(self) -> dict[str, Any]:
        age = None if self.last_frame_at is None else max(0.0, self._clock() - self.last_frame_at)
        out = {
            "connected": self.connected,
            "reader_fps": round(self.source_fps, 2),
            "reader_drops": self.reader_drops,
            "encode_ms": round(self.encode_ms, 2),
            "encoded_frames": self.encoded_frames,
            "publish_failures": self.publish_failures,
            "last_frame_age_s": None if age is None else round(age, 2),
        }
        if self._zero_copy_source is not None and hasattr(self._zero_copy_source, "stats"):
            out["decode_telemetry"] = self._zero_copy_source.stats.to_dict()
        return out

    # ── reader loop ───────────────────────────────────────────────────────
    def _release(self) -> None:
        if self._zero_copy_source is not None:
            try:
                self._zero_copy_source.close()
            except Exception:
                logger.debug("Camera %s zero-copy source close failed", self.camera_id, exc_info=True)
        if self._capture is not None:
            try:
                self._capture.release()
            except Exception:
                logger.debug("Camera %s release failed", self.camera_id, exc_info=True)
        self._capture = None
        self.connected = False

    def _wait(self, seconds: float) -> None:
        self._stop_event.wait(seconds)

    def run(self) -> None:
        backoff = self._initial_backoff_s
        try:
            while not self._stop_event.is_set():
                if self._paused.is_set():
                    self._release()
                    self._wait(0.25)
                    continue
                if self._zero_copy_source is not None:
                    try:
                        zc_frame = self._zero_copy_source.read_next(
                            on_annexb_packet=self._on_annexb_packet
                        )
                    except Exception:
                        zc_frame = None
                        logger.debug("Camera %s zero-copy read raised", self.camera_id, exc_info=True)
                    if zc_frame is not None:
                        if not self.connected:
                            logger.info("Camera %s zero-copy capture reader connected", self.camera_id)
                        self.connected = True
                        backoff = self._initial_backoff_s
                        self._store(zc_frame)
                    else:
                        self.connected = False
                        if getattr(self._zero_copy_source, "can_reconnect", False):
                            reset_fn = getattr(self._zero_copy_source, "reset_stream", None)
                            if callable(reset_fn):
                                reset_fn()
                            logger.warning(
                                "Camera %s unavailable (%s); retry in %.0fs",
                                self.camera_id,
                                redact_url_credentials(self.source_uri),
                                backoff,
                            )
                            self._wait(backoff)
                            backoff = min(backoff * 2, self._max_backoff_s)
                        else:
                            self._wait(0.05)
                    continue
                if self._capture is None:
                    try:
                        capture = self._open_capture(self.source_uri, self.source_type)
                    except Exception:
                        capture = None
                        logger.debug("Camera %s open raised", self.camera_id, exc_info=True)
                    if capture is None or not capture.isOpened():
                        if capture is not None:
                            capture.release()
                        logger.warning(
                            "Camera %s unavailable (%s); retry in %.0fs",
                            self.camera_id,
                            redact_url_credentials(self.source_uri),
                            backoff,
                        )
                        self._wait(backoff)
                        backoff = min(backoff * 2, self._max_backoff_s)
                        continue
                    self._capture = capture
                    self.connected = True
                    backoff = self._initial_backoff_s
                    logger.info("Camera %s capture reader connected", self.camera_id)
                try:
                    ok, frame = self._capture.read()
                except Exception:
                    ok, frame = False, None
                    logger.debug("Camera %s read raised", self.camera_id, exc_info=True)
                if not ok or frame is None:
                    logger.warning("Camera %s frame read failed; reconnecting", self.camera_id)
                    self._release()
                    self._wait(backoff)
                    backoff = min(backoff * 2, self._max_backoff_s)
                    continue
                self._store(frame)
        finally:
            self._release()
            if self.budget is not None:
                self.budget.release(self.camera_id)

    def _store(self, frame) -> CapturedFrame:
        ts = self._wall_clock()
        now = self._clock()
        with self._lock:
            if self._slot is not None and self._slot.seq > self._consumed_seq:
                self.reader_drops += 1
            self._seq += 1
            if isinstance(frame, CapturedFrame):
                captured = frame
            else:
                captured = CapturedFrame(frame=frame, seq=self._seq, ts=ts)
            self._slot = captured
        if self._gpu_bus is not None and getattr(captured, "gpu_rgb_chw", None) is not None:
            try:
                self._gpu_bus.ingest_dlpack(
                    self.camera_id,
                    captured.gpu_rgb_chw,
                    pix_fmt="rgb",
                    seq=captured.seq,
                )
            except Exception:
                logger.debug("Camera %s GPU bus zero-copy ingest skipped", self.camera_id, exc_info=True)
        self.last_frame_at = now
        self._fps_window_frames += 1
        elapsed = now - self._fps_window_start
        if elapsed >= 2.0:
            self.source_fps = self._fps_window_frames / elapsed
            self._fps_window_frames = 0
            self._fps_window_start = now
        try:
            self.publish_live(captured)
        except Exception:
            logger.debug("Camera %s live publish failed", self.camera_id, exc_info=True)
        return captured

    def publish_live(self, captured: CapturedFrame) -> None:
        """Encode and publish ``captured`` when a viewer or the still is due."""
        if self.publisher is None:
            return
        levels = self.demand.levels(self.camera_id) if self.demand is not None else frozenset()
        now = self._clock()
        live_due = False
        if levels:
            interval = (
                self.budget.interval(self.camera_id, len(levels), self.settings.max_fps)
                if self.budget is not None
                else 1.0 / self.settings.max_fps
            )
            # Tolerate source-timing jitter so a 15 fps camera is not halved.
            live_due = now - self._last_live_encode >= interval * _PACING_TOLERANCE
        elif self.budget is not None:
            self.budget.release(self.camera_id)
        fast_still = bool(levels) or (
            self.demand is not None and self.demand.legacy_fast(self.camera_id)
        )
        legacy_interval = LEGACY_FAST_INTERVAL_S if fast_still else LEGACY_IDLE_INTERVAL_S
        legacy_due = now - self._last_legacy_encode >= legacy_interval * _PACING_TOLERANCE
        if not live_due and not legacy_due:
            return
        if not self.publisher.available():
            return
        started = time.perf_counter()
        image = self._resize(captured.frame, self.settings.max_side)
        variants: dict[int, bytes] = {}
        base_jpeg: bytes | None = None
        if live_due:
            for level in sorted(levels):
                jpeg = self._encode(image, self.settings.quality(level))
                if jpeg is None:
                    continue
                if level == 0:
                    base_jpeg = jpeg
                variants[level] = pack_frame(captured.seq, captured.ts, jpeg)
            self._last_live_encode = now
        legacy_jpeg = None
        if legacy_due:
            legacy_jpeg = base_jpeg or self._encode(image, self.settings.quality(0))
            self._last_legacy_encode = now
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.encode_ms = elapsed_ms if self.encode_ms == 0 else self.encode_ms * 0.8 + elapsed_ms * 0.2
        self.encoded_frames += len(variants)
        if not self.publisher.publish_frame(self.camera_id, variants, legacy_jpeg):
            self.publish_failures += 1


# ── perception packets ────────────────────────────────────────────────────


@dataclass
class _Kinematics:
    sx: float
    sy: float
    ts: float
    vx: float = 0.0
    vy: float = 0.0


class TrackKinematics:
    """EMA-smoothed centres and velocities per track in the capture_ts domain."""

    def __init__(self, *, position_alpha: float = 0.5, velocity_alpha: float = 0.4, max_gap_s: float = 1.0):
        self.position_alpha = position_alpha
        self.velocity_alpha = velocity_alpha
        self.max_gap_s = max_gap_s
        self._state: dict[int, _Kinematics] = {}

    def update(self, track_id: int, cx: float, cy: float, box_width: float, ts: float) -> tuple[float, float]:
        state = self._state.get(track_id)
        if state is None:
            self._state[track_id] = _Kinematics(cx, cy, ts)
            return 0.0, 0.0
        dt = ts - state.ts
        if dt <= 0:
            return state.vx, state.vy
        if dt > self.max_gap_s:
            self._state[track_id] = _Kinematics(cx, cy, ts)
            return 0.0, 0.0
        sx = state.sx + self.position_alpha * (cx - state.sx)
        sy = state.sy + self.position_alpha * (cy - state.sy)
        inst_vx = (sx - state.sx) / dt
        inst_vy = (sy - state.sy) / dt
        vx = state.vx + self.velocity_alpha * (inst_vx - state.vx)
        vy = state.vy + self.velocity_alpha * (inst_vy - state.vy)
        limit = MAX_EXTRAPOLATION_BOX_FRACTION * max(box_width, 1.0) / EXTRAPOLATION_WINDOW_S
        speed = math.hypot(vx, vy)
        if speed > limit:
            vx, vy = vx * limit / speed, vy * limit / speed
        self._state[track_id] = _Kinematics(sx, sy, ts, vx, vy)
        return vx, vy

    def prune(self, active_ids: Iterable[int]) -> None:
        keep = set(active_ids)
        for track_id in list(self._state):
            if track_id not in keep:
                del self._state[track_id]


@dataclass(frozen=True)
class TrackView:
    track_id: int
    class_name: str
    score: float
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in source pixels
    age_s: float
    velocity: tuple[float, float] = (0.0, 0.0)


def _zone_polygons(zones: Iterable[dict]) -> list[tuple[int, list]]:
    polygons = []
    for zone in zones:
        polygon = zone.get("polygon") or []
        if zone.get("is_enabled", True) and len(polygon) >= 3 and zone.get("id") is not None:
            if zone.get("zone_type") == "entry_line":
                continue
            polygons.append((int(zone["id"]), polygon))
    return polygons


def encode_packet(packet: dict) -> bytes:
    return json.dumps(packet, separators=(",", ":"), allow_nan=False).encode("utf-8")


def build_perception_packet(
    *,
    seq: int,
    ts: float,
    width: int,
    height: int,
    infer_ms: float | None,
    ai_fps: float,
    tracks: Iterable[TrackView],
    zones: Iterable[dict] = (),
    pt: dict | None = None,
    max_bytes: int = MAX_PACKET_BYTES,
) -> dict:
    """Build a perception packet (``t: "p"``) that fits in ``max_bytes``."""
    polygons = _zone_polygons(zones)
    hits: dict[int, list[int]] = {}
    objs = []
    w = max(int(width), 1)
    h = max(int(height), 1)
    for track in tracks:
        x1, y1, x2, y2 = track.box
        cx = ((x1 + x2) / 2) / w
        cy = ((y1 + y2) / 2) / h
        for zone_id, polygon in polygons:
            if point_in_polygon(cx, cy, polygon):
                hits.setdefault(zone_id, []).append(int(track.track_id))
        objs.append(
            {
                "id": int(track.track_id),
                "c": str(track.class_name)[:24],
                "p": round(float(track.score), 2),
                "b": [int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))],
                "age": round(float(track.age_s), 1),
                "v": [round(float(track.velocity[0]), 1), round(float(track.velocity[1]), 1)],
            }
        )
    focus = sorted({track_id for ids in hits.values() for track_id in ids})
    focus_set = set(focus)
    objs.sort(key=lambda obj: (obj["id"] not in focus_set, -obj["p"], obj["id"]))
    packet: dict = {
        "t": "p",
        "seq": int(seq),
        "ts": round(float(ts), 3),
        "w": w,
        "h": h,
        "ms": None if infer_ms is None else round(float(infer_ms), 1),
        "fps": round(float(ai_fps), 1),
        "objs": objs,
        "zones": [{"id": zone_id, "hit": sorted(ids)} for zone_id, ids in sorted(hits.items())],
        "focus": focus,
    }
    if isinstance(pt, dict) and pt:
        packet["pt"] = dict(pt)
    if len(encode_packet(packet)) > max_bytes and "pt" in packet:
        pt_copy = dict(packet["pt"])
        if pt_copy.get("sk"):
            pt_copy["sk"] = []
        if not pt_copy.get("sk") and "risk" not in pt_copy and not pt_copy.get("inactive"):
            packet.pop("pt", None)
        else:
            packet["pt"] = pt_copy
    while len(encode_packet(packet)) > max_bytes and packet["objs"]:
        removed = packet["objs"].pop()
        packet["zones"] = [
            {"id": z["id"], "hit": [i for i in z["hit"] if i != removed["id"]]} for z in packet["zones"]
        ]
        packet["zones"] = [z for z in packet["zones"] if z["hit"]]
        packet["focus"] = [i for i in packet["focus"] if i != removed["id"]]
    return packet


def build_alert_event(
    *,
    seq: int | None,
    ts: float,
    track_id: int | None,
    alert_type: str,
    severity: str,
    zone_name: str | None,
    event_id: str,
    flood: bool,
) -> dict:
    """Build an alert event packet (``t: "e"``). Never contains identities."""
    label = alert_type.replace("_", " ").capitalize()
    text = f"ALERT · {label}" + (f" · {zone_name}" if zone_name else "")
    return {
        "t": "e",
        "kind": "alert",
        "seq": None if seq is None else int(seq),
        "ts": round(float(ts), 3),
        "id": None if track_id is None else int(track_id),
        "sev": severity,
        "type": alert_type,
        "text": text[:160],
        "event": event_id,
        "flood": bool(flood),
    }


class LiveOutput:
    """Shared live publishing context handed to each detection pipeline."""

    def __init__(self, publisher: TransientPublisher, demand: LiveDemand | None) -> None:
        self.publisher = publisher
        self.demand = demand

    def watched(self, camera_id: int) -> bool:
        return self.demand is not None and self.demand.watched(camera_id)

    def publish_packet(self, camera_id: int, packet: dict, *, force: bool = False) -> bool:
        if not force and not self.watched(camera_id):
            return False
        return self.publisher.publish_meta(camera_id, encode_packet(packet))
