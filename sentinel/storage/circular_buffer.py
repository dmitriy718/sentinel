"""Zero-Disk Pre-Roll RAM Circular Ring Buffer for Flash Endurance Protection."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("sentinel.storage.circular_buffer")


@dataclass
class BufferedFrame:
    """A single frame cached in RAM circular buffer."""

    frame_index: int
    timestamp: float
    data: bytes
    is_keyframe: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def size_bytes(self) -> int:
        return len(self.data)


class PreRollCircularBuffer:
    """
    Fixed-duration zero-disk circular ring buffer resident entirely in RAM.
    Prevents flash drive endurance wear by only writing to disk when an alert triggers.
    """

    def __init__(
        self,
        camera_id: int,
        duration_seconds: float = 5.0,
        fps: float = 30.0,
        max_memory_bytes: int = 32 * 1024 * 1024,  # 32 MB default cap per camera
    ) -> None:
        self.camera_id = camera_id
        self.duration_seconds = max(1.0, duration_seconds)
        self.fps = max(1.0, fps)
        self.max_frames = int(self.duration_seconds * self.fps)
        self.max_memory_bytes = max_memory_bytes

        self._buffer: deque[BufferedFrame] = deque(maxlen=self.max_frames)
        self._lock = threading.Lock()
        self._frame_counter: int = 0
        self._total_frames_pushed: int = 0
        self._total_bytes_buffered: int = 0
        self._total_bytes_evicted: int = 0

    def push(
        self,
        frame_bytes: bytes,
        timestamp: float | None = None,
        is_keyframe: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> BufferedFrame | None:
        """Push a frame into RAM circular buffer, evicting oldest frames if full."""
        if len(frame_bytes) > self.max_memory_bytes:
            logger.warning(
                "Dropping oversized frame (%d bytes > %d max) for camera %s",
                len(frame_bytes),
                self.max_memory_bytes,
                self.camera_id,
            )
            return None
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._frame_counter += 1
            frame = BufferedFrame(
                frame_index=self._frame_counter,
                timestamp=ts,
                data=frame_bytes,
                is_keyframe=is_keyframe,
                metadata=metadata or {},
            )

            # If deque is at maxlen, an eviction will happen
            if len(self._buffer) == self._buffer.maxlen and len(self._buffer) > 0:
                oldest = self._buffer[0]
                self._total_bytes_evicted += oldest.size_bytes
                self._total_bytes_buffered -= oldest.size_bytes

            self._buffer.append(frame)
            self._total_frames_pushed += 1
            self._total_bytes_buffered += frame.size_bytes

            # Memory cap enforcement
            while self._total_bytes_buffered > self.max_memory_bytes and len(self._buffer) > 1:
                evicted = self._buffer.popleft()
                self._total_bytes_evicted += evicted.size_bytes
                self._total_bytes_buffered -= evicted.size_bytes

            return frame

    def get_preroll(self, duration_seconds: float | None = None) -> list[BufferedFrame]:
        """
        Extract pre-roll frames from RAM up to requested duration.
        Zero disk read required.
        """
        req_dur = duration_seconds if duration_seconds is not None else self.duration_seconds
        now = time.time()
        cutoff = now - req_dur

        with self._lock:
            frames = [f for f in self._buffer if f.timestamp >= cutoff]
            # If timestamps were simulated or relative, return the slice of last N frames
            if not frames and self._buffer:
                target_count = min(len(self._buffer), int(req_dur * self.fps))
                if target_count <= 0:
                    return []
                frames = list(self._buffer)[-target_count:]
            return list(frames)

    def clear(self) -> None:
        """Flush the circular buffer."""
        with self._lock:
            self._buffer.clear()
            self._total_bytes_buffered = 0

    def get_telemetry(self) -> dict[str, Any]:
        """Telemetry on buffer capacity and flash endurance savings."""
        with self._lock:
            cur_count = len(self._buffer)
            cur_bytes = self._total_bytes_buffered
            earliest_ts = self._buffer[0].timestamp if self._buffer else None
            latest_ts = self._buffer[-1].timestamp if self._buffer else None
            buffered_seconds = (latest_ts - earliest_ts) if (latest_ts and earliest_ts) else 0.0

            return {
                "camera_id": self.camera_id,
                "duration_seconds_target": self.duration_seconds,
                "fps_target": self.fps,
                "max_frames_capacity": self.max_frames,
                "current_frame_count": cur_count,
                "current_memory_bytes": cur_bytes,
                "current_memory_mb": round(cur_bytes / (1024 * 1024), 2),
                "buffered_timespan_seconds": round(buffered_seconds, 2),
                "total_frames_pushed": self._total_frames_pushed,
                "flash_writes_avoided_bytes": self._total_bytes_evicted,
                "flash_writes_avoided_mb": round(self._total_bytes_evicted / (1024 * 1024), 2),
            }


class PreRollManager:
    """Global manager for all camera RAM circular ring buffers."""

    def __init__(self, max_cameras: int = 128) -> None:
        self._buffers: OrderedDict[int, PreRollCircularBuffer] = OrderedDict()
        self._max_cameras = max(1, int(max_cameras))
        self._lock = threading.Lock()

    def get_or_create_buffer(
        self,
        camera_id: int,
        duration_seconds: float = 5.0,
        fps: float = 30.0,
    ) -> PreRollCircularBuffer:
        """Get or initialize the circular buffer for a camera (LRU-bounded)."""
        with self._lock:
            buf = self._buffers.get(camera_id)
            if buf is not None:
                self._buffers.move_to_end(camera_id)
                return buf
            while len(self._buffers) >= self._max_cameras:
                self._buffers.popitem(last=False)
            buf = PreRollCircularBuffer(
                camera_id=camera_id,
                duration_seconds=duration_seconds,
                fps=fps,
            )
            self._buffers[camera_id] = buf
            return buf

    def remove_camera(self, camera_id: int) -> bool:
        """Drop and clear a camera's pre-roll buffer."""
        with self._lock:
            buf = self._buffers.pop(camera_id, None)
        if buf is None:
            return False
        buf.clear()
        return True

    def push_frame(
        self,
        camera_id: int,
        frame_bytes: bytes,
        timestamp: float | None = None,
        is_keyframe: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> BufferedFrame | None:
        """Push a frame to the designated camera buffer."""
        buf = self.get_or_create_buffer(camera_id)
        return buf.push(frame_bytes, timestamp, is_keyframe, metadata)

    def extract_preroll(
        self,
        camera_id: int,
        duration_seconds: float | None = None,
    ) -> list[BufferedFrame]:
        """Extract RAM pre-roll frames for an alert."""
        with self._lock:
            buf = self._buffers.get(camera_id)
            if buf is not None:
                self._buffers.move_to_end(camera_id)
        if buf is None:
            return []
        return buf.get_preroll(duration_seconds)

    def get_global_telemetry(self) -> dict[str, Any]:
        """System-wide telemetry of RAM buffers and flash wear metrics.

        Not tenant-scoped: never expose this directly to tenant users. Use
        ``get_telemetry_for_cameras`` with an authorized camera ID set instead.
        """
        with self._lock:
            buffers = list(self._buffers.values())
        return self._aggregate_telemetry(buffers)

    def get_telemetry_for_cameras(self, camera_ids: Iterable[int]) -> dict[str, Any]:
        """Telemetry restricted to buffers belonging to the given camera IDs."""
        allowed = set(camera_ids)
        with self._lock:
            buffers = [b for cid, b in self._buffers.items() if cid in allowed]
        return self._aggregate_telemetry(buffers)

    @staticmethod
    def _aggregate_telemetry(buffers: list[PreRollCircularBuffer]) -> dict[str, Any]:
        per_camera = [b.get_telemetry() for b in buffers]
        total_ram = sum(b["current_memory_bytes"] for b in per_camera)
        total_avoided = sum(b["flash_writes_avoided_bytes"] for b in per_camera)
        total_frames = sum(b["current_frame_count"] for b in per_camera)

        return {
            "active_camera_buffers": len(buffers),
            "total_frames_in_ram": total_frames,
            "total_ram_allocated_bytes": total_ram,
            "total_ram_allocated_mb": round(total_ram / (1024 * 1024), 2),
            "cumulative_flash_writes_avoided_mb": round(total_avoided / (1024 * 1024), 2),
            "cameras": per_camera,
        }


# Singleton manager
global_preroll_manager = PreRollManager()
