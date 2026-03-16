"""Timelapse service — generates compressed timelapses from stored camera frames."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from sentinel.config import SentinelConfig

logger = logging.getLogger("sentinel.services.timelapse")

TIMELAPSE_FPS = 10  # playback speed
TIMELAPSE_DIR = "timelapses"


def get_timelapse_dir(config: SentinelConfig) -> Path:
    """Get the timelapse output directory, creating it if needed."""
    base = Path(config.storage.clips_dir).parent / TIMELAPSE_DIR
    base.mkdir(parents=True, exist_ok=True)
    return base


def generate_timelapse(
    config: SentinelConfig,
    camera_id: int,
    frames: list,
    label: str = "",
) -> str | None:
    """Generate a timelapse video from a list of frames.

    Returns the output file path, or None if not enough frames.
    """
    if len(frames) < 5:
        logger.info("Not enough frames (%d) for timelapse", len(frames))
        return None

    output_dir = get_timelapse_dir(config)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_label = label.replace(" ", "_")[:30] if label else "timelapse"
    filename = f"camera{camera_id}_{safe_label}_{timestamp}.mp4"
    output_path = output_dir / filename

    import cv2

    h, w = frames[0].shape[:2]
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(output_path), fourcc, TIMELAPSE_FPS, (w, h))

    try:
        for frame in frames:
            if frame.shape[:2] != (h, w):
                frame = cv2.resize(frame, (w, h))
            writer.write(frame)
    finally:
        writer.release()

    size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info(
        "Timelapse generated: %s (%d frames, %.1f MB)",
        output_path,
        len(frames),
        size_mb,
    )
    return str(output_path)


def list_timelapses(config: SentinelConfig, camera_id: int | None = None) -> list[dict]:
    """List available timelapse files, optionally filtered by camera."""
    output_dir = get_timelapse_dir(config)
    results = []

    for f in sorted(output_dir.glob("*.mp4"), reverse=True):
        name = f.stem
        # Parse camera ID from filename (camera{id}_...)
        if name.startswith("camera"):
            try:
                cam_id = int(name.split("_")[0].replace("camera", ""))
            except ValueError:
                cam_id = None
        else:
            cam_id = None

        if camera_id is not None and cam_id != camera_id:
            continue

        stat = f.stat()
        results.append({
            "filename": f.name,
            "path": str(f),
            "camera_id": cam_id,
            "size_bytes": stat.st_size,
            "created_at": datetime.fromtimestamp(
                stat.st_ctime, tz=timezone.utc
            ).isoformat(),
        })

    return results
