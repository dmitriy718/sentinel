"""Memory-bounded pre-roll and alert clip recording."""

from __future__ import annotations

from collections.abc import Callable
import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

logger = logging.getLogger("sentinel.inference.recorder")


@dataclass
class _ActiveRecording:
    clip_path: str
    thumbnail_path: str
    finish_at: float
    frames: list[bytes]
    frame_bytes: int
    source_event_ids: set[str]


class ClipRecorder:
    """Maintain compressed pre-roll and serialize at most one clip at a time."""

    def __init__(
        self,
        clips_dir: str,
        tenant_id: int,
        camera_id: int,
        pre_roll_seconds: float = 5.0,
        post_roll_seconds: float = 10.0,
        fps: int = 8,
        max_buffer_mb: int = 32,
        completion_callback: Callable[
            [set[str], str, str, float, int, str | None], None
        ]
        | None = None,
    ):
        if fps < 1 or fps > 30:
            raise ValueError("Recording FPS must be between 1 and 30")
        if pre_roll_seconds < 0 or post_roll_seconds < 0:
            raise ValueError("Recording durations cannot be negative")
        self.clips_dir = Path(clips_dir)
        self.tenant_id = tenant_id
        self.camera_id = camera_id
        self.pre_roll_seconds = pre_roll_seconds
        self.post_roll_seconds = post_roll_seconds
        self.fps = fps
        self._sample_interval = 1.0 / fps
        self._max_buffer_bytes = max_buffer_mb * 1024 * 1024
        self._completion_callback = completion_callback

        max_frames = max(1, int(pre_roll_seconds * fps))
        self._buffer: deque[tuple[float, bytes]] = deque(maxlen=max_frames)
        self._buffer_bytes = 0
        self._last_sample_at = 0.0
        self._active: _ActiveRecording | None = None
        self._writes_in_flight = 0
        self._closed = False
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=f"clip-writer-{camera_id}",
        )

    @staticmethod
    def _encode_frame(frame: np.ndarray, quality: int = 72) -> bytes | None:
        ok, encoded = cv2.imencode(
            ".jpg",
            frame,
            [cv2.IMWRITE_JPEG_QUALITY, quality],
        )
        return encoded.tobytes() if ok else None

    def feed_frame(self, frame: np.ndarray) -> None:
        """Sample and JPEG-compress a frame for bounded pre/post-roll storage."""
        now = time.monotonic()
        if now - self._last_sample_at < self._sample_interval:
            return
        encoded = self._encode_frame(frame)
        if encoded is None:
            logger.warning("Could not encode camera %s frame for clip buffer", self.camera_id)
            return
        self._last_sample_at = now

        finished: _ActiveRecording | None = None
        with self._lock:
            if self._closed:
                return
            if len(self._buffer) == self._buffer.maxlen and self._buffer:
                self._buffer_bytes -= len(self._buffer[0][1])
            self._buffer.append((now, encoded))
            self._buffer_bytes += len(encoded)
            while self._buffer and self._buffer_bytes > self._max_buffer_bytes:
                _, removed = self._buffer.popleft()
                self._buffer_bytes -= len(removed)

            if self._active is not None:
                self._active.frames.append(encoded)
                self._active.frame_bytes += len(encoded)
                if (
                    now >= self._active.finish_at
                    or self._active.frame_bytes >= self._max_buffer_bytes
                ):
                    finished = self._active
                    self._active = None

        if finished is not None:
            self._submit_recording(finished)

    def trigger_recording(
        self,
        trigger_frame: np.ndarray,
        source_event_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Start one bounded clip or reuse an active clip during an alert burst."""
        source_event_id = source_event_id or uuid.uuid4().hex
        with self._lock:
            if self._closed:
                return None, None
            if self._active is not None:
                self._active.source_event_ids.add(source_event_id)
                return self._active.clip_path, self._active.thumbnail_path
            if self._writes_in_flight:
                logger.warning(
                    "Skipping overlapping clip on camera %s while writer is busy",
                    self.camera_id,
                )
                return None, None

        alert_id = uuid.uuid4().hex[:12]
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        clip_dir = (
            self.clips_dir / str(self.tenant_id) / str(self.camera_id) / date_str
        )
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip_path = str(clip_dir / f"{alert_id}.mp4")
        thumbnail_path = str(clip_dir / f"{alert_id}_thumb.jpg")

        thumbnail = self._encode_frame(trigger_frame, quality=85)
        if thumbnail is None:
            logger.error("Could not encode alert thumbnail for camera %s", self.camera_id)
            return None, None
        temporary = Path(f"{thumbnail_path}.tmp")
        temporary.write_bytes(thumbnail)
        os.replace(temporary, thumbnail_path)

        trigger_encoded = self._encode_frame(trigger_frame)
        if trigger_encoded is None:
            Path(thumbnail_path).unlink(missing_ok=True)
            return None, None

        with self._lock:
            frames = [encoded for _, encoded in self._buffer]
            if not frames or frames[-1] != trigger_encoded:
                frames.append(trigger_encoded)
            self._active = _ActiveRecording(
                clip_path=clip_path,
                thumbnail_path=thumbnail_path,
                finish_at=time.monotonic() + self.post_roll_seconds,
                frames=frames,
                frame_bytes=sum(map(len, frames)),
                source_event_ids={source_event_id},
            )
            recording = self._active

        if self.post_roll_seconds == 0:
            with self._lock:
                self._active = None
            self._submit_recording(recording)
        return clip_path, thumbnail_path

    def _submit_recording(self, recording: _ActiveRecording) -> None:
        with self._lock:
            self._writes_in_flight += 1
        future = self._executor.submit(
            self._write_clip,
            recording.clip_path,
            recording.frames,
        )

        def complete(_future) -> None:
            with self._lock:
                self._writes_in_flight -= 1
            exception = _future.exception()
            if exception is not None:
                logger.error("Clip writer failed: %s", exception, exc_info=exception)
            if self._completion_callback is not None:
                output = Path(recording.clip_path)
                size_bytes = (
                    output.stat().st_size
                    if exception is None and output.is_file()
                    else 0
                )
                try:
                    self._completion_callback(
                        set(recording.source_event_ids),
                        recording.clip_path,
                        recording.thumbnail_path,
                        len(recording.frames) / self.fps,
                        size_bytes,
                        str(exception)[:200] if exception is not None else None,
                    )
                except Exception:
                    logger.exception(
                        "Clip completion callback failed for camera %s",
                        self.camera_id,
                    )

        future.add_done_callback(complete)

    def _write_clip(self, clip_path: str, encoded_frames: list[bytes]) -> None:
        """Write compressed frames to MP4, then make it browser-compatible."""
        if not encoded_frames:
            raise ValueError("Cannot write a clip without frames")

        # 1. Try high-performance direct ffmpeg pipe encoding
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is not None:
            try:
                proc = subprocess.Popen(
                    [
                        ffmpeg,
                        "-nostdin",
                        "-y",
                        "-f", "image2pipe",
                        "-vcodec", "mjpeg",
                        "-framerate", str(self.fps),
                        "-i", "pipe:0",
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", "28",
                        "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart",
                        "-an",
                        clip_path,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for encoded in encoded_frames:
                    proc.stdin.write(encoded)
                proc.stdin.close()
                ret = proc.wait(timeout=30)
                if ret == 0 and Path(clip_path).is_file() and Path(clip_path).stat().st_size > 0:
                    logger.info(
                        "Clip saved via ffmpeg pipe: %s (%d KB, %d frames)",
                        clip_path,
                        Path(clip_path).stat().st_size // 1024,
                        len(encoded_frames),
                    )
                    return
            except Exception as e:
                logger.warning("Direct ffmpeg pipe write failed (%s); trying fallback writer", e)

        # 2. Fallback to OpenCV VideoWriter
        first = cv2.imdecode(
            np.frombuffer(encoded_frames[0], dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        if first is None:
            raise ValueError("Could not decode the first buffered frame")
        height, width = first.shape[:2]
        raw_path = f"{clip_path}.raw.mp4"
        writer = None
        for fourcc_code in ("mp4v", "avc1", "MJPG", "XVID"):
            try:
                w = cv2.VideoWriter(
                    raw_path,
                    cv2.VideoWriter_fourcc(*fourcc_code),
                    self.fps,
                    (width, height),
                )
                if w.isOpened():
                    writer = w
                    break
            except Exception:
                continue

        if writer is not None and writer.isOpened():
            try:
                for encoded in encoded_frames:
                    frame = cv2.imdecode(
                        np.frombuffer(encoded, dtype=np.uint8),
                        cv2.IMREAD_COLOR,
                    )
                    if frame is None:
                        continue
                    if frame.shape[1] != width or frame.shape[0] != height:
                        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
                    writer.write(frame)
            finally:
                writer.release()
            self._transcode_to_h264(raw_path, clip_path)
        else:
            logger.warning("Could not initialize VideoWriter; copying snapshot to clip fallback")
            Path(clip_path).write_bytes(encoded_frames[0])

        output = Path(clip_path)
        if not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError("Clip writer did not produce a valid output file")
        logger.info(
            "Clip saved: %s (%d KB, %d frames)",
            clip_path,
            output.stat().st_size // 1024,
            len(encoded_frames),
        )

    @staticmethod
    def _transcode_to_h264(src: str, dst: str) -> None:
        """Re-encode a clip using a low-memory ffmpeg process when available."""
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            logger.info("ffmpeg is unavailable; retaining the MP4V clip")
            source = Path(src)
            destination = Path(dst)
            if source.exists() and not destination.exists():
                os.replace(source, destination)
            return
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-y",
                    "-i",
                    src,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "28",
                    "-movflags",
                    "+faststart",
                    "-an",
                    dst,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=True,
            )
            Path(src).unlink(missing_ok=True)
        except (
            subprocess.CalledProcessError,
            FileNotFoundError,
            subprocess.TimeoutExpired,
        ) as exc:
            logger.warning("H.264 transcode unavailable (%s); retaining MP4V clip", exc)
            source = Path(src)
            destination = Path(dst)
            if source.exists():
                if destination.exists():
                    destination.unlink()
                os.replace(source, destination)

    def shutdown(self, wait: bool = True) -> None:
        """Flush an active clip and close the single writer thread."""
        active: _ActiveRecording | None
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active = self._active
            self._active = None
        if active is not None:
            self._submit_recording(active)
        self._executor.shutdown(wait=wait, cancel_futures=not wait)
