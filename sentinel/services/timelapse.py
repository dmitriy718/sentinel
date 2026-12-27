"""Timelapse service — generates compressed timelapses from stored camera frames."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sentinel.config import SentinelConfig

logger = logging.getLogger("sentinel.services.timelapse")

TIMELAPSE_FPS = 10  # playback speed
TIMELAPSE_DIR = "timelapses"
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9_-]+")
MAX_TIMELAPSE_FRAMES = 3_600
MAX_FRAME_PIXELS = 3840 * 2160
MAX_TIMELAPSES_LISTED = 500


def get_timelapse_dir(
    config: SentinelConfig, tenant_id: int, *, create: bool = True
) -> Path:
    """Get an isolated tenant timelapse directory.

    Read paths pass ``create=False``: timelapse storage is read-only to the
    API process, so listing must not try to create directories.
    """
    if tenant_id < 1:
        raise ValueError("tenant_id must be positive")
    base = Path(config.storage.clips_dir).parent / TIMELAPSE_DIR / str(tenant_id)
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def generate_timelapse(
    config: SentinelConfig,
    tenant_id: int,
    camera_id: int,
    frames: list,
    label: str = "",
) -> str | None:
    """Generate a timelapse video from a list of frames.

    Returns the output file path, or None if not enough frames.
    """
    if isinstance(camera_id, bool) or not isinstance(camera_id, int) or camera_id < 1:
        raise ValueError("camera_id must be a positive integer")
    if len(frames) < 5:
        logger.info("Not enough frames (%d) for timelapse", len(frames))
        return None
    if len(frames) > MAX_TIMELAPSE_FRAMES:
        raise ValueError(
            f"Timelapse is limited to {MAX_TIMELAPSE_FRAMES} frames"
        )

    output_dir = get_timelapse_dir(config, tenant_id).resolve()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    safe_label = _SAFE_LABEL_RE.sub("_", label).strip("_")[:30] or "timelapse"
    filename = f"camera{camera_id}_{safe_label}_{timestamp}_{uuid.uuid4().hex[:8]}.mp4"
    output_path = (output_dir / filename).resolve()
    if output_path.is_symlink() or output_path == output_dir or not output_path.is_relative_to(output_dir):
        raise ValueError("Timelapse output path escapes tenant directory")

    import cv2

    h, w = frames[0].shape[:2]
    if h < 1 or w < 1 or h * w > MAX_FRAME_PIXELS:
        raise ValueError("Timelapse frame dimensions are unsupported")
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(output_path), fourcc, TIMELAPSE_FPS, (w, h))
    if not writer.isOpened():
        writer.release()
        output_path.unlink(missing_ok=True)
        raise RuntimeError("Video encoder could not be opened")

    try:
        for frame in frames:
            if frame is None or not hasattr(frame, "shape"):
                raise ValueError("Timelapse contains an invalid frame")
            if frame.shape[:2] != (h, w):
                frame = cv2.resize(frame, (w, h))
            writer.write(frame)
    except Exception:
        writer.release()
        output_path.unlink(missing_ok=True)
        raise
    else:
        writer.release()

    size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info(
        "Timelapse generated: %s (%d frames, %.1f MB)",
        output_path,
        len(frames),
        size_mb,
    )
    return str(output_path)


def list_timelapses(
    config: SentinelConfig,
    tenant_id: int,
    camera_ids: set[int],
    camera_id: int | None = None,
) -> list[dict]:
    """List available timelapse files, optionally filtered by camera."""
    output_dir = get_timelapse_dir(config, tenant_id, create=False)
    results = []
    if not output_dir.is_dir():
        return results

    for f in sorted(output_dir.glob("*.mp4"), reverse=True):
        if f.is_symlink() or not f.is_file():
            continue
        name = f.stem
        # Parse camera ID from filename (camera{id}_...)
        if name.startswith("camera"):
            try:
                cam_id = int(name.split("_")[0].replace("camera", ""))
            except ValueError:
                cam_id = None
        else:
            cam_id = None

        if cam_id not in camera_ids:
            continue
        if camera_id is not None and cam_id != camera_id:
            continue

        try:
            stat = f.stat()
        except OSError:
            continue
        results.append({
            "filename": f.name,
            "url": f"/api/timelapse/download/{f.name}",
            "camera_id": cam_id,
            "size_bytes": stat.st_size,
            "created_at": datetime.fromtimestamp(
                stat.st_ctime, tz=timezone.utc
            ).isoformat(),
        })
        if len(results) >= MAX_TIMELAPSES_LISTED:
            break

    return results
