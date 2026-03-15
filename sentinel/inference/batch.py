"""Multi-stream batched inference — process multiple camera frames in one YOLO call.

Ultralytics YOLO supports passing a list of frames for batched inference.
This module coordinates multiple camera captures into single batched calls
to maximize GPU utilization.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger("sentinel.inference.batch")


class MultiStreamBatcher:
    """Captures frames from multiple cameras and runs batched inference.

    Instead of one YOLO call per camera per frame, this batches N camera
    frames into a single inference call, improving GPU utilization.
    """

    def __init__(self, sources: list[dict], model: Any):
        """
        Args:
            sources: List of {"camera_id": int, "uri": str, "type": str}
            model: Loaded YOLO model instance.
        """
        self.sources = sources
        self.model = model
        self.captures: dict[int, cv2.VideoCapture] = {}

    def open_cameras(self) -> None:
        """Open all camera sources."""
        for src in self.sources:
            cam_id = src["camera_id"]
            if src["type"] == "usb":
                try:
                    idx = int(src["uri"].replace("/dev/video", ""))
                except ValueError:
                    idx = 0
                cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
            else:
                cap = cv2.VideoCapture(src["uri"])

            if cap.isOpened():
                self.captures[cam_id] = cap
                logger.info(f"Opened camera {cam_id}: {src['uri']}")
            else:
                logger.warning(f"Cannot open camera {cam_id}: {src['uri']}")

    def close_cameras(self) -> None:
        """Release all camera captures."""
        for cap in self.captures.values():
            cap.release()
        self.captures.clear()

    def grab_batch(self) -> dict[int, np.ndarray]:
        """Grab one frame from each camera.

        Returns:
            Dict mapping camera_id -> frame (numpy array).
        """
        frames = {}
        for cam_id, cap in self.captures.items():
            ret, frame = cap.read()
            if ret:
                frames[cam_id] = frame
        return frames

    def infer_batch(
        self, frames: dict[int, np.ndarray], conf: float = 0.5
    ) -> dict[int, Any]:
        """Run batched inference on multiple frames.

        Args:
            frames: Dict of camera_id -> frame.
            conf: Confidence threshold.

        Returns:
            Dict of camera_id -> YOLO result.
        """
        if not frames:
            return {}

        cam_ids = list(frames.keys())
        frame_list = [frames[cid] for cid in cam_ids]

        # YOLO accepts a list of frames for batched inference
        results = self.model(frame_list, verbose=False, conf=conf)

        return {cam_ids[i]: results[i] for i in range(len(cam_ids))}

    def benchmark(self, num_iterations: int = 30, conf: float = 0.5) -> dict:
        """Benchmark batched vs individual inference.

        Returns:
            Dict with FPS comparisons.
        """
        frames = self.grab_batch()
        if not frames:
            return {"error": "No frames captured"}

        cam_ids = list(frames.keys())
        frame_list = [frames[cid] for cid in cam_ids]
        n_cameras = len(frame_list)

        # Warmup
        for _ in range(3):
            self.model(frame_list, verbose=False, conf=conf)

        # Batched inference
        start = time.time()
        for _ in range(num_iterations):
            self.model(frame_list, verbose=False, conf=conf)
        batch_time = time.time() - start
        batch_fps = (num_iterations * n_cameras) / batch_time

        # Individual inference (one frame at a time)
        start = time.time()
        for _ in range(num_iterations):
            for frame in frame_list:
                self.model(frame, verbose=False, conf=conf)
        individual_time = time.time() - start
        individual_fps = (num_iterations * n_cameras) / individual_time

        return {
            "cameras": n_cameras,
            "iterations": num_iterations,
            "batch_fps": round(batch_fps, 1),
            "individual_fps": round(individual_fps, 1),
            "speedup": round(batch_fps / max(individual_fps, 0.1), 2),
            "batch_time_per_frame_ms": round(batch_time / (num_iterations * n_cameras) * 1000, 1),
            "individual_time_per_frame_ms": round(individual_time / (num_iterations * n_cameras) * 1000, 1),
        }
