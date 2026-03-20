"""Pre-roll buffer and clip recording."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("sentinel.inference.recorder")


class ClipRecorder:
    """Maintains a pre-roll buffer and records alert clips."""

    def __init__(
        self,
        clips_dir: str,
        tenant_id: int,
        camera_id: int,
        pre_roll_seconds: float = 10.0,
        post_roll_seconds: float = 20.0,
        fps: int = 15,
    ):
        self.clips_dir = Path(clips_dir)
        self.tenant_id = tenant_id
        self.camera_id = camera_id
        self.pre_roll_seconds = pre_roll_seconds
        self.post_roll_seconds = post_roll_seconds
        self.fps = fps

        max_frames = int(pre_roll_seconds * fps)
        self._buffer: deque[np.ndarray] = deque(maxlen=max_frames)
        self._recording = False
        self._lock = threading.Lock()

    def feed_frame(self, frame: np.ndarray) -> None:
        """Add a frame to the pre-roll circular buffer."""
        with self._lock:
            self._buffer.append(frame.copy())

    def trigger_recording(self, trigger_frame: np.ndarray) -> tuple[str, str]:
        """Start recording a clip. Returns (clip_path, thumbnail_path)."""
        alert_id = uuid.uuid4().hex[:12]
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        clip_dir = self.clips_dir / str(self.tenant_id) / str(self.camera_id) / date_str
        clip_dir.mkdir(parents=True, exist_ok=True)

        clip_path = str(clip_dir / f"{alert_id}.mp4")
        thumb_path = str(clip_dir / f"{alert_id}_thumb.jpg")

        cv2.imwrite(thumb_path, trigger_frame)

        with self._lock:
            pre_roll_frames = list(self._buffer)

        thread = threading.Thread(
            target=self._write_clip,
            args=(clip_path, pre_roll_frames, trigger_frame),
            daemon=True,
        )
        thread.start()

        return clip_path, thumb_path

    def _write_clip(
        self,
        clip_path: str,
        pre_roll_frames: list[np.ndarray],
        trigger_frame: np.ndarray,
    ) -> None:
        """Write pre-roll frames + post-roll to a browser-playable H.264 MP4.

        OpenCV writes raw MPEG-4 Part 2 first, then ffmpeg re-encodes to
        H.264 + AAC in an MP4 container that browsers can play natively.
        """
        try:
            if not pre_roll_frames:
                pre_roll_frames = [trigger_frame]

            h, w = pre_roll_frames[0].shape[:2]
            # Write raw clip with mp4v (reliable across all platforms)
            raw_path = clip_path + ".raw.mp4"
            fourcc = cv2.VideoWriter.fourcc(*"mp4v")
            writer = cv2.VideoWriter(raw_path, fourcc, self.fps, (w, h))

            for frame in pre_roll_frames:
                writer.write(frame)

            post_frames = int(self.post_roll_seconds * self.fps)
            for _ in range(post_frames):
                time.sleep(1.0 / self.fps)
                with self._lock:
                    if self._buffer:
                        writer.write(self._buffer[-1])

            writer.release()

            # Re-encode to H.264 for browser playback
            self._transcode_to_h264(raw_path, clip_path)

            file_size = Path(clip_path).stat().st_size
            logger.info(f"Clip saved: {clip_path} ({file_size / 1024:.0f} KB)")
        except Exception as e:
            logger.error(f"Clip recording failed: {e}")
            # If transcode failed but raw exists, keep it as fallback
            raw = Path(clip_path + ".raw.mp4")
            if raw.exists() and not Path(clip_path).exists():
                raw.rename(clip_path)

    @staticmethod
    def _transcode_to_h264(src: str, dst: str) -> None:
        """Re-encode a clip from MPEG-4 Part 2 to H.264 using ffmpeg."""
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", src,
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "28",
                    "-movflags", "+faststart",  # web-friendly: moov atom at start
                    "-an",  # no audio
                    dst,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=True,
            )
            # Remove raw file after successful transcode
            Path(src).unlink(missing_ok=True)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.warning(f"H.264 transcode failed ({e}), keeping raw clip")
            # Fall back to raw file
            if Path(src).exists() and not Path(dst).exists():
                Path(src).rename(dst)
