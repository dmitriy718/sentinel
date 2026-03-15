"""A/B testing framework for comparing YOLO model versions.

Runs two models on the same frames and logs detection differences.
Allows data-driven comparison before switching to a new model.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import redis as redis_lib

logger = logging.getLogger("sentinel.inference.ab_testing")


@dataclass
class DetectionResult:
    class_name: str
    confidence: float
    bbox: tuple[float, float, float, float]


@dataclass
class ABComparison:
    """Comparison results between model A and model B for a single frame."""
    frame_id: int
    model_a_detections: list[DetectionResult]
    model_b_detections: list[DetectionResult]
    model_a_count: int = 0
    model_b_count: int = 0
    matches: int = 0  # detections found by both models
    a_only: int = 0   # detections only in model A
    b_only: int = 0   # detections only in model B


class ABTestRunner:
    """Runs A/B comparison between two YOLO models.

    Model A = current production model
    Model B = candidate new model

    Runs both models on every Nth frame and logs the comparison.
    """

    def __init__(
        self,
        model_a_path: str,
        model_b_path: str,
        every_n_frames: int = 10,
        iou_threshold: float = 0.5,
        redis_url: str = "redis://127.0.0.1:6379/0",
        log_dir: str = "/mnt/sentinel-data/ab_tests",
    ):
        self.model_a_path = model_a_path
        self.model_b_path = model_b_path
        self.every_n_frames = every_n_frames
        self.iou_threshold = iou_threshold
        self.redis_url = redis_url
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)

        self._model_a = None
        self._model_b = None
        self._frame_count = 0
        self._comparisons: list[dict] = []

        # Aggregate stats
        self.stats = {
            "frames_compared": 0,
            "model_a_total_detections": 0,
            "model_b_total_detections": 0,
            "total_matches": 0,
            "a_only_total": 0,
            "b_only_total": 0,
        }

    def load_models(self) -> None:
        """Load both models."""
        from ultralytics import YOLO

        logger.info(f"A/B Test: Loading model A: {self.model_a_path}")
        self._model_a = YOLO(self.model_a_path, task="detect")

        logger.info(f"A/B Test: Loading model B: {self.model_b_path}")
        self._model_b = YOLO(self.model_b_path, task="detect")

    def process_frame(self, frame, conf: float = 0.5) -> dict | None:
        """Process a frame through both models if it's an Nth frame.

        Returns comparison dict if this frame was tested, None otherwise.
        """
        self._frame_count += 1
        if self._frame_count % self.every_n_frames != 0:
            return None

        if self._model_a is None or self._model_b is None:
            return None

        # Run both models
        results_a = self._model_a(frame, verbose=False, conf=conf)
        results_b = self._model_b(frame, verbose=False, conf=conf)

        dets_a = self._extract_detections(results_a[0])
        dets_b = self._extract_detections(results_b[0])

        # Match detections by IoU
        matches, a_only, b_only = self._match_detections(dets_a, dets_b)

        comparison = {
            "frame": self._frame_count,
            "model_a_count": len(dets_a),
            "model_b_count": len(dets_b),
            "matches": matches,
            "a_only": a_only,
            "b_only": b_only,
            "model_a_classes": [d.class_name for d in dets_a],
            "model_b_classes": [d.class_name for d in dets_b],
        }

        self._comparisons.append(comparison)
        self.stats["frames_compared"] += 1
        self.stats["model_a_total_detections"] += len(dets_a)
        self.stats["model_b_total_detections"] += len(dets_b)
        self.stats["total_matches"] += matches
        self.stats["a_only_total"] += a_only
        self.stats["b_only_total"] += b_only

        # Publish stats to Redis for dashboard
        try:
            r = redis_lib.Redis.from_url(self.redis_url)
            r.set("sentinel:ab_test", json.dumps(self.get_summary()), ex=60)
        except Exception:
            pass

        return comparison

    def _extract_detections(self, result) -> list[DetectionResult]:
        """Extract detections from YOLO result."""
        dets = []
        if result.boxes is not None:
            for box in result.boxes:
                dets.append(DetectionResult(
                    class_name=result.names[int(box.cls[0])],
                    confidence=float(box.conf[0]),
                    bbox=tuple(box.xyxy[0].tolist()),
                ))
        return dets

    def _iou(self, box_a: tuple, box_b: tuple) -> float:
        """Compute IoU between two boxes."""
        x1 = max(box_a[0], box_b[0])
        y1 = max(box_a[1], box_b[1])
        x2 = min(box_a[2], box_b[2])
        y2 = min(box_a[3], box_b[3])
        inter = max(0, x2 - x1) * max(0, y2 - y1)
        if inter == 0:
            return 0.0
        area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
        area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
        return inter / (area_a + area_b - inter)

    def _match_detections(
        self, dets_a: list[DetectionResult], dets_b: list[DetectionResult]
    ) -> tuple[int, int, int]:
        """Match detections between two models by IoU.

        Returns (matches, a_only, b_only).
        """
        matched_b = set()
        matches = 0

        for det_a in dets_a:
            best_iou = 0
            best_idx = -1
            for i, det_b in enumerate(dets_b):
                if i in matched_b:
                    continue
                if det_a.class_name != det_b.class_name:
                    continue
                iou = self._iou(det_a.bbox, det_b.bbox)
                if iou > best_iou:
                    best_iou = iou
                    best_idx = i

            if best_iou >= self.iou_threshold and best_idx >= 0:
                matched_b.add(best_idx)
                matches += 1

        a_only = len(dets_a) - matches
        b_only = len(dets_b) - len(matched_b)
        return matches, a_only, b_only

    def get_summary(self) -> dict:
        """Get A/B test summary statistics."""
        n = self.stats["frames_compared"]
        if n == 0:
            return {"status": "no_data", "frames_compared": 0}

        total_a = self.stats["model_a_total_detections"]
        total_b = self.stats["model_b_total_detections"]

        return {
            "status": "running",
            "frames_compared": n,
            "model_a": {
                "path": self.model_a_path,
                "total_detections": total_a,
                "avg_per_frame": round(total_a / n, 1),
                "unique_detections": self.stats["a_only_total"],
            },
            "model_b": {
                "path": self.model_b_path,
                "total_detections": total_b,
                "avg_per_frame": round(total_b / n, 1),
                "unique_detections": self.stats["b_only_total"],
            },
            "agreement": {
                "matched_detections": self.stats["total_matches"],
                "agreement_rate": round(
                    self.stats["total_matches"] / max(total_a, 1) * 100, 1
                ),
            },
        }

    def save_results(self) -> str:
        """Save A/B test results to disk."""
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        result_path = self.log_dir / f"ab_test_{timestamp}.json"
        result_path.write_text(json.dumps({
            "summary": self.get_summary(),
            "comparisons": self._comparisons[-100:],  # last 100 frames
        }, indent=2))
        logger.info(f"A/B test results saved to {result_path}")
        return str(result_path)
