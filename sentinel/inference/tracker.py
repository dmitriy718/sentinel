"""Lightweight object tracker using centroid-based tracking.

Assigns persistent track IDs across frames by matching detections
to existing tracks via IoU and centroid distance. This is a simple
tracker for Sub-Project 3 — ByteTrack integration via DeepStream
comes in a later optimization pass.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Track:
    """A tracked object with position history."""

    track_id: int
    class_name: str
    positions: list[tuple[float, float]] = field(default_factory=list)
    timestamps: list[float] = field(default_factory=list)
    last_seen: float = 0.0
    bbox: tuple[float, float, float, float] = (0, 0, 0, 0)
    confidence: float = 0.0
    created_at: float = field(default_factory=time.monotonic)

    @property
    def centroid(self) -> tuple[float, float]:
        """Current centroid position (normalized 0-1)."""
        if self.positions:
            return self.positions[-1]
        return (0.0, 0.0)

    @property
    def prev_centroid(self) -> tuple[float, float] | None:
        """Previous centroid position, or None if only one position."""
        if len(self.positions) >= 2:
            return self.positions[-2]
        return None

    def update(
        self,
        cx: float,
        cy: float,
        bbox: tuple,
        class_name: str,
        confidence: float | None = None,
        now: float | None = None,
    ) -> None:
        """Update track with new position."""
        now = time.monotonic() if now is None else now
        self.positions.append((cx, cy))
        self.timestamps.append(now)
        self.last_seen = now
        self.bbox = bbox
        self.class_name = class_name
        if confidence is not None:
            self.confidence = float(confidence)

        # Keep only last 60 positions to bound memory
        if len(self.positions) > 60:
            self.positions = self.positions[-60:]
            self.timestamps = self.timestamps[-60:]


def _iou(box_a: tuple, box_b: tuple) -> float:
    """Compute IoU between two boxes (x1, y1, x2, y2)."""
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])

    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter == 0:
        return 0.0

    area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
    union = area_a + area_b - inter

    return inter / union if union > 0 else 0.0


class CentroidTracker:
    """Simple centroid + IoU tracker.

    Matches new detections to existing tracks by IoU overlap.
    Creates new tracks for unmatched detections, removes stale tracks.
    """

    def __init__(self, max_disappeared: float = 2.0, iou_threshold: float = 0.3):
        self._next_id = 1
        self._tracks: dict[int, Track] = {}
        self.max_disappeared = max_disappeared
        self.iou_threshold = iou_threshold
        # Monotonic time of the latest update(); tracks whose last_seen equals
        # it were matched to a detection in that frame.
        self.last_update = 0.0

    @property
    def tracks(self) -> dict[int, Track]:
        return self._tracks

    def update(
        self, detections: list[dict], capture_ts: float | None = None
    ) -> list[Track]:
        """Update tracker with new frame detections.

        Args:
            detections: List of dicts with keys: cx, cy, x1, y1, x2, y2, class_name, confidence

        Returns:
            List of active tracks after update.
        """
        now = time.monotonic()
        self.last_update = now

        # Remove stale tracks
        stale = [
            tid for tid, t in self._tracks.items()
            if (now - t.last_seen) > self.max_disappeared
        ]
        for tid in stale:
            del self._tracks[tid]

        if not detections:
            return list(self._tracks.values())

        if not self._tracks:
            # No existing tracks — create new ones for all detections
            for det in detections:
                track = Track(
                    track_id=self._next_id,
                    class_name=det["class_name"],
                    created_at=now,
                )
                track.update(
                    det["cx"], det["cy"],
                    (det["x1"], det["y1"], det["x2"], det["y2"]),
                    det["class_name"],
                    det.get("confidence"),
                    now,
                )
                self._tracks[self._next_id] = track
                self._next_id += 1
            return list(self._tracks.values())

        # Match detections to existing tracks by IoU
        matched_tracks: set[int] = set()
        matched_dets: set[int] = set()

        # Compute IoU matrix and greedily match
        pairs = []
        for tid, track in self._tracks.items():
            for di, det in enumerate(detections):
                if track.class_name != det["class_name"]:
                    continue
                det_box = (det["x1"], det["y1"], det["x2"], det["y2"])
                iou = _iou(track.bbox, det_box)
                if iou >= self.iou_threshold:
                    pairs.append((iou, tid, di))

        # Sort by IoU descending, greedily assign
        pairs.sort(key=lambda x: x[0], reverse=True)
        for iou_val, tid, di in pairs:
            if tid in matched_tracks or di in matched_dets:
                continue
            det = detections[di]
            self._tracks[tid].update(
                det["cx"], det["cy"],
                (det["x1"], det["y1"], det["x2"], det["y2"]),
                det["class_name"],
                det.get("confidence"),
                now,
            )
            matched_tracks.add(tid)
            matched_dets.add(di)

        # Create new tracks for unmatched detections
        for di, det in enumerate(detections):
            if di not in matched_dets:
                track = Track(
                    track_id=self._next_id,
                    class_name=det["class_name"],
                    created_at=now,
                )
                track.update(
                    det["cx"], det["cy"],
                    (det["x1"], det["y1"], det["x2"], det["y2"]),
                    det["class_name"],
                    det.get("confidence"),
                    now,
                )
                self._tracks[self._next_id] = track
                self._next_id += 1

        return list(self._tracks.values())

    def current(self) -> list[Track]:
        """Tracks matched to a detection in the most recent update()."""
        return [t for t in self._tracks.values() if t.last_seen == self.last_update]
