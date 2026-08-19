"""Adaptive Frame Sampling and Low-Resolution Motion Proposal Engine."""

from __future__ import annotations

import dataclasses
import logging
import time
from typing import Any

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

from sentinel.models.motion_proposal import MotionProposalConfig

logger = logging.getLogger("sentinel.inference.motion_proposal")


@dataclasses.dataclass
class MotionProposalResult:
    """Result of adaptive frame motion proposal evaluation."""

    skip_inference: bool
    motion_energy: float
    is_forced_keyframe: bool
    proposal_bboxes: list[list[float]]  # Normalized [xmin, ymin, xmax, ymax]
    active_pixel_count: int
    grid_resolution: tuple[int, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "skip_inference": self.skip_inference,
            "motion_energy": round(self.motion_energy, 5),
            "is_forced_keyframe": self.is_forced_keyframe,
            "proposal_bboxes": self.proposal_bboxes,
            "active_pixel_count": self.active_pixel_count,
            "grid_resolution": list(self.grid_resolution),
        }


class CameraMotionState:
    """Stateful tracking for temporal frame difference and heartbeat sampling."""

    def __init__(self) -> None:
        self.prev_grid: Any = None
        self.last_deep_inference_time: float = 0.0
        self.total_frames_processed: int = 0
        self.total_frames_skipped: int = 0


class AdaptiveMotionProposalEngine:
    """Pre-screens idle video frames with ultra-fast spatial difference grids to save ~60-80% compute."""

    def __init__(self) -> None:
        self._states: dict[int, CameraMotionState] = {}

    def get_or_create_state(self, camera_id: int) -> CameraMotionState:
        if camera_id not in self._states:
            self._states[camera_id] = CameraMotionState()
        return self._states[camera_id]

    def process_frame(
        self,
        camera_id: int,
        frame: Any,
        config: MotionProposalConfig | None = None,
        timestamp: float | None = None,
    ) -> MotionProposalResult:
        """
        Evaluate frame motion energy and propose ROI bounding boxes.
        Returns skip_inference=True if static scene below threshold.
        """
        if timestamp is None:
            timestamp = time.perf_counter()

        grid_w = (config.grid_width if config and config.grid_width else 64)
        grid_h = (config.grid_height if config and config.grid_height else 36)

        if cv2 is None or np is None or frame is None:
            return MotionProposalResult(
                skip_inference=False,
                motion_energy=1.0,
                is_forced_keyframe=True,
                proposal_bboxes=[[0.0, 0.0, 1.0, 1.0]],
                active_pixel_count=grid_w * grid_h,
                grid_resolution=(grid_w, grid_h),
            )
        thresh = (config.motion_energy_threshold if config and config.motion_energy_threshold is not None else 0.015)
        min_pixels = (config.min_motion_area_pixels if config and config.min_motion_area_pixels else 4)
        forced_sec = (config.force_keyframe_interval_sec if config and config.force_keyframe_interval_sec else 5.0)
        enabled = (config.is_enabled if config and config.is_enabled is not None else True)

        state = self.get_or_create_state(camera_id)
        state.total_frames_processed += 1

        # 1. Convert to grayscale and downsample to low-res grid
        if len(frame.shape) == 3 and frame.shape[2] == 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        else:
            gray = frame

        current_grid = cv2.resize(gray, (grid_w, grid_h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0

        # First frame bootstrap
        if state.prev_grid is None or not enabled:
            state.prev_grid = current_grid
            state.last_deep_inference_time = timestamp
            return MotionProposalResult(
                skip_inference=False,
                motion_energy=1.0,
                is_forced_keyframe=True,
                proposal_bboxes=[[0.0, 0.0, 1.0, 1.0]],
                active_pixel_count=grid_w * grid_h,
                grid_resolution=(grid_w, grid_h),
            )

        # 2. Compute absolute difference grid
        diff = np.abs(current_grid - state.prev_grid)
        motion_mask = (diff > 0.08).astype(np.uint8)  # Active difference pixels

        active_pixels = int(np.sum(motion_mask))
        total_pixels = grid_w * grid_h
        motion_energy = float(active_pixels / float(total_pixels))

        # Update temporal reference
        state.prev_grid = current_grid

        # 3. Calculate spatial motion proposal bounding boxes
        proposal_bboxes: list[list[float]] = []
        if active_pixels >= min_pixels:
            contours, _ = cv2.findContours(motion_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for c in contours:
                if cv2.contourArea(c) >= min_pixels:
                    x, y, w, h = cv2.boundingRect(c)
                    # Normalize to [0.0, 1.0] with slight margin padding
                    xmin = max(0.0, (x - 1) / float(grid_w))
                    ymin = max(0.0, (y - 1) / float(grid_h))
                    xmax = min(1.0, (x + w + 1) / float(grid_w))
                    ymax = min(1.0, (y + h + 1) / float(grid_h))
                    proposal_bboxes.append([round(xmin, 4), round(ymin, 4), round(xmax, 4), round(ymax, 4)])

        # 4. Check Heartbeat Keyframe Forced Cadence
        time_since_last = timestamp - state.last_deep_inference_time
        is_forced_keyframe = time_since_last >= forced_sec

        # 5. Skip Decision
        if is_forced_keyframe:
            skip_inference = False
            state.last_deep_inference_time = timestamp
        elif motion_energy >= thresh or active_pixels >= min_pixels:
            skip_inference = False
            state.last_deep_inference_time = timestamp
        else:
            skip_inference = True
            state.total_frames_skipped += 1

        return MotionProposalResult(
            skip_inference=skip_inference,
            motion_energy=motion_energy,
            is_forced_keyframe=is_forced_keyframe,
            proposal_bboxes=proposal_bboxes if proposal_bboxes else ([[0.0, 0.0, 1.0, 1.0]] if not skip_inference else []),
            active_pixel_count=active_pixels,
            grid_resolution=(grid_w, grid_h),
        )

    def get_camera_metrics(self, camera_id: int) -> dict[str, Any]:
        state = self._states.get(camera_id)
        if not state:
            return {
                "camera_id": camera_id,
                "total_frames_processed": 0,
                "total_frames_skipped": 0,
                "compute_saved_pct": 0.0,
            }
        pct = (
            (state.total_frames_skipped / float(state.total_frames_processed) * 100.0)
            if state.total_frames_processed > 0
            else 0.0
        )
        return {
            "camera_id": camera_id,
            "total_frames_processed": state.total_frames_processed,
            "total_frames_skipped": state.total_frames_skipped,
            "compute_saved_pct": round(pct, 2),
        }

    def get_aggregate_metrics(self) -> dict[str, Any]:
        total_p = sum(s.total_frames_processed for s in self._states.values())
        total_s = sum(s.total_frames_skipped for s in self._states.values())
        pct = (total_s / float(total_p) * 100.0) if total_p > 0 else 0.0
        return {
            "active_cameras_tracked": len(self._states),
            "total_frames_processed": total_p,
            "total_frames_skipped": total_s,
            "total_compute_saved_pct": round(pct, 2),
        }


global_motion_proposal_engine = AdaptiveMotionProposalEngine()
