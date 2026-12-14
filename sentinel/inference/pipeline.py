"""Detection pipeline — camera capture -> YOLO inference -> alerts.

Uses OpenCV capture + Ultralytics YOLO for Sub-Project 2.
DeepStream integration comes in a later optimization pass.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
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

import redis

from sentinel.alert_engine import AlertEngine
from sentinel.config import SentinelConfig
from sentinel.inference.capture import open_video_capture
from sentinel.inference.counter import PeopleCounter
from sentinel.inference.engine import ModelManager
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.trace import InferenceTrace
from sentinel.inference.tracker import CentroidTracker
from sentinel.inference.zones import point_in_polygon
from sentinel.services.heatmap import record_detection
from sentinel.utils.network import redact_url_credentials

logger = logging.getLogger("sentinel.inference.pipeline")

_SPOOL_LIMIT_BYTES = 64 * 1024 * 1024
_SPOOL_DRAIN_BATCH = 256


class DetectionPipeline:
    """Main inference pipeline — one per camera."""

    # Classes that trigger alerts even without a zone configured
    ALERT_ANY_CLASSES = {"knife", "gun"}
    # Classes that trigger critical safety alerts
    SAFETY_CLASSES = {"smoke", "fire", "flame"}
    # Classes that trigger alerts when detect_all is True
    DETECT_ALL_CLASSES = {"person", "car", "truck", "bus", "motorcycle", "bicycle"}
    # Classes whose bounding box should mask out person detections (e.g. TV)
    SCREEN_CLASSES = {"tv", "laptop", "monitor"}
    INTRUSION_ZONE_TYPES = {"restricted", "property"}

    def __init__(
        self,
        camera_id: int,
        tenant_id: int,
        source_uri: str,
        source_type: str,
        config: SentinelConfig,
        zones: list[dict] | None = None,
        model_name: str | None = None,
        save_clips: bool = True,
        detect_all: bool = True,
        profile_config: dict | None = None,
    ):
        self.camera_id = camera_id
        self.tenant_id = tenant_id
        self.source_uri = source_uri
        self.source_type = source_type
        self.config = config
        self.zones = zones or []
        self.running = False
        self.save_clips = save_clips
        self.detect_all = detect_all
        self._configured_save_clips = save_clips
        self._configured_detect_all = detect_all
        self.profile_config = profile_config or {}

        self.model_manager = ModelManager(config.storage.models_dir)
        self.alert_engine = AlertEngine()
        self.redis_client = redis.Redis.from_url(config.redis.url)
        self.recorder = ClipRecorder(
            clips_dir=config.storage.clips_dir,
            tenant_id=tenant_id,
            camera_id=camera_id,
            completion_callback=self._clip_completed,
        )
        self.tracker = CentroidTracker(max_disappeared=5.0, iou_threshold=0.15)
        self.people_counter = PeopleCounter()
        self._model = None
        self._model_name = model_name or config.inference.model_name
        self._last_heartbeat = 0.0
        self._last_count_publish = 0.0
        spool_dir = Path(config.storage.logs_dir) / "alert-spool"
        spool_dir.mkdir(parents=True, exist_ok=True)
        self._alert_spool = spool_dir / f"camera-{camera_id}.jsonl"
        self._alert_spool_draining = (
            spool_dir / f"camera-{camera_id}.draining.jsonl"
        )
        self._alert_spool_lock = threading.Lock()
        self._spool_overflow_count = 0
        # Appearance-based people counting state
        self._active_person_tracks: set[int] = set()
        self._entered_count = 0
        self._exited_count = 0
        self._count_reset_date = ""
        self._appearance_counts: dict | None = None
        # Persistent screen box tracking — TVs don't move, so we remember
        # their locations even when YOLO doesn't detect the TV every frame
        self._known_screens: list[tuple[float, float, float, float]] = []
        self._screen_last_seen: float = 0.0
        # Minimum person bounding box area (normalized) to count as real
        # A person on a small TV will have a tiny bounding box
        self._min_person_area = 0.01  # 1% of frame
        # Human-readable record of what the models actually output (no pixels).
        self.trace = InferenceTrace(self.redis_client, camera_id)

    @staticmethod
    def _boxes_overlap(
        box_a: tuple[float, float, float, float],
        box_b: tuple[float, float, float, float],
        threshold: float = 0.5,
    ) -> bool:
        """Check if box_a overlaps box_b by at least `threshold` of box_a's area."""
        ax1, ay1, ax2, ay2 = box_a
        bx1, by1, bx2, by2 = box_b
        ix1 = max(ax1, bx1)
        iy1 = max(ay1, by1)
        ix2 = min(ax2, bx2)
        iy2 = min(ay2, by2)
        if ix1 >= ix2 or iy1 >= iy2:
            return False
        inter = (ix2 - ix1) * (iy2 - iy1)
        area_a = max((ax2 - ax1) * (ay2 - ay1), 1e-9)
        return (inter / area_a) >= threshold

    def _update_screen_boxes(self, result, w: int, h: int) -> None:
        """Track TV/screen positions persistently.

        TVs are static objects — once detected, remember their position.
        Refresh when re-detected, expire after 60 seconds of no detection.
        """
        now = time.monotonic()
        new_screens: list[tuple[float, float, float, float]] = []
        if result.boxes is not None:
            for box in result.boxes:
                cls_id = int(box.cls[0])
                class_name = result.names.get(cls_id, "unknown")
                if class_name in self.SCREEN_CLASSES:
                    x1, y1, x2, y2 = box.xyxy[0].tolist()
                    new_screens.append((x1 / w, y1 / h, x2 / w, y2 / h))

        if new_screens:
            self._known_screens = new_screens
            self._screen_last_seen = now
        elif now - self._screen_last_seen > 60:
            # No TV detected for 60s — maybe it was turned off or moved
            self._known_screens = []

    def _is_on_screen(
        self,
        person_box: tuple[float, float, float, float],
    ) -> bool:
        """Check if a person detection overlaps with a known screen.

        Uses two strategies:
        1. Overlap: person box overlaps >= 50% with a screen box
        2. Size: person box is smaller than the screen (person on TV is tiny)
        """
        px1, py1, px2, py2 = person_box
        person_area = (px2 - px1) * (py2 - py1)

        for screen in self._known_screens:
            sx1, sy1, sx2, sy2 = screen
            screen_area = (sx2 - sx1) * (sy2 - sy1)

            # If person box overlaps significantly with screen box
            if self._boxes_overlap(person_box, screen, threshold=0.4):
                return True

            # If person is fully inside the screen (with margin)
            margin = 0.03
            if (px1 >= sx1 - margin and py1 >= sy1 - margin
                    and px2 <= sx2 + margin and py2 <= sy2 + margin):
                return True

            # If person is smaller than or similar size to TV and overlaps at all
            if person_area <= screen_area * 1.2 and self._boxes_overlap(person_box, screen, threshold=0.2):
                return True

        return False

    def _load_model(self):
        from ultralytics import YOLO

        from sentinel.inference.gpu import require_gpu

        # Inference never runs on CPU: this raises GPUUnavailableError instead.
        self._gpu = require_gpu(0)

        model_path = self.model_manager.resolve_runtime_model(
            self._model_name,
            self.config.inference.precision,
        )
        if model_path.suffix == ".engine":
            logger.info("Loading verified TensorRT engine: %s", model_path)
            self._model = YOLO(str(model_path), task="detect")
        else:
            logger.info("Loading verified portable model: %s", model_path)
            self._model = YOLO(str(model_path))
        self._use_half = (
            model_path.suffix == ".pt"
            and self.config.inference.precision == "fp16"
        )

    @staticmethod
    def _cuda_available() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except ImportError:
            return False

    def _open_camera(self) -> cv2.VideoCapture:
        cap = open_video_capture(self.source_uri, self.source_type)

        if not cap.isOpened():
            cap.release()
            raise RuntimeError(
                f"Cannot open camera: {redact_url_credentials(self.source_uri)}"
            )
        return cap

    def run(self) -> None:
        """Run the detection loop (blocking)."""
        self.running = True
        cap: cv2.VideoCapture | None = None
        reconnect_delay = 1.0

        try:
            self._load_model()
            logger.info("Pipeline started for camera %s", self.camera_id)
            while self.running:
                if cap is None:
                    try:
                        cap = self._open_camera()
                        reconnect_delay = 1.0
                        logger.info("Camera %s connected", self.camera_id)
                    except RuntimeError as exc:
                        logger.warning(
                            "Camera %s unavailable (%s); retrying in %.0fs",
                            self.camera_id,
                            exc,
                            reconnect_delay,
                        )
                        self._interruptible_wait(reconnect_delay)
                        reconnect_delay = min(reconnect_delay * 2, 30.0)
                        continue

                ret, frame = cap.read()
                if not ret or frame is None:
                    logger.warning(
                        "Camera %s frame read failed; reconnecting", self.camera_id
                    )
                    cap.release()
                    cap = None
                    continue

                results = self._model(
                    frame,
                    verbose=False,
                    conf=self.config.inference.confidence_threshold,
                    imgsz=self.config.inference.input_size,
                    quantize=16 if self._use_half else None,
                    device=self._gpu.device_index,
                )

                if results:
                    self.process_result(frame, results[0])

        except Exception:
            logger.exception("Pipeline failed for camera %s", self.camera_id)
            raise
        finally:
            if cap is not None:
                cap.release()
            self.recorder.shutdown(wait=True)
            try:
                self.redis_client.close()
            except Exception:
                logger.debug("Redis connection close failed", exc_info=True)
            self.running = False
            logger.info("Pipeline stopped for camera %s", self.camera_id)

    def _interruptible_wait(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while self.running and time.monotonic() < deadline:
            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

    def stop(self):
        self.running = False

    def process_result(
        self,
        frame: np.ndarray,
        result,
        *,
        infer_ms: float | None = None,
        device: str = "GPU",
    ) -> None:
        """Process one externally or locally inferred frame for this camera."""
        self._trace_detections(result, infer_ms=infer_ms, device=device)
        self.recorder.feed_frame(frame)
        h, w = frame.shape[:2]
        self._update_screen_boxes(result, w, h)
        self._process_detections(frame, result)
        self._track_and_count(frame, result)
        self._publish_frame(self._draw_detections(frame, result))
        self._publish_people_count()
        self._heartbeat()

    def _trace_detections(self, result, *, infer_ms: float | None, device: str) -> None:
        detections: list[tuple[str, float]] = []
        boxes = getattr(result, "boxes", None)
        if boxes is not None:
            for box in boxes:
                detections.append(
                    (result.names.get(int(box.cls[0]), "unknown"), float(box.conf[0]))
                )
        self.trace.detections(
            detections,
            model=self._model_name,
            device=device,
            infer_ms=infer_ms,
            threshold=self.config.inference.confidence_threshold,
        )

    def shutdown(self) -> None:
        """Release camera-specific resources in a shared-model runtime."""
        self.running = False
        self.recorder.shutdown(wait=True)
        self.redis_client.close()

    def _publish_frame(self, frame: np.ndarray) -> None:
        """Encode frame as JPEG and publish to Redis for live view streaming."""
        now = time.monotonic()
        if now - getattr(self, "_last_frame_publish", 0.0) < 0.066:
            return
        self._last_frame_publish = now
        try:
            _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            self.redis_client.set(
                f"sentinel:frame:{self.camera_id}",
                buf.tobytes(),
                ex=5,  # expire after 5 seconds if pipeline stops
            )
        except Exception:
            pass  # non-critical — don't crash pipeline for stream failure

    def _heartbeat(self) -> None:
        """Mark camera as online in Redis (every 10 seconds)."""
        now = time.monotonic()
        if now - self._last_heartbeat < 10:
            return
        self._last_heartbeat = now
        try:
            self.redis_client.setex(
                f"sentinel:heartbeat:{self.camera_id}", 30, "1"
            )
            self._drain_alert_spool()
        except Exception:
            pass

    def _draw_detections(self, frame: np.ndarray, result) -> np.ndarray:
        """Draw bounding boxes and labels on frame for live view."""
        annotated = frame.copy()
        if result.boxes is None or len(result.boxes) == 0:
            return annotated

        for box in result.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
            class_name = result.names.get(cls_id, "unknown")

            # Color by class
            color = (0, 255, 0)  # green default
            if class_name == "person":
                color = (0, 200, 255)  # orange
            elif class_name in ("knife", "gun"):
                color = (0, 0, 255)  # red
            elif class_name in ("car", "truck", "bus"):
                color = (255, 200, 0)  # cyan

            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            label = f"{class_name} {conf:.0%}"
            (w, h), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(annotated, (x1, y1 - h - 6), (x1 + w, y1), color, -1)
            cv2.putText(annotated, label, (x1, y1 - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)

        return annotated

    def _process_detections(self, frame: np.ndarray, result) -> None:
        if result.boxes is None or len(result.boxes) == 0:
            return

        # Check Redis for runtime toggles (save_clips, detect_all)
        try:
            prefix = f"sentinel:tenant:{self.tenant_id}:config"
            toggle = self.redis_client.get(f"{prefix}:save_clips")
            self.save_clips = (
                toggle != b"0"
                if toggle is not None
                else self._configured_save_clips
            )
            toggle = self.redis_client.get(f"{prefix}:detect_all")
            self.detect_all = (
                toggle != b"0"
                if toggle is not None
                else self._configured_detect_all
            )
            if self.redis_client.get("sentinel:control:disable_clip_writes") == b"1":
                self.save_clips = False
        except Exception:
            pass

        h, w = frame.shape[:2]

        # Separate alert zones (polygons) from counting zones (entry lines)
        # Entry lines are for people counting, not for triggering alerts
        alert_zones = [
            z for z in self.zones
            if z.get("zone_type") in self.INTRUSION_ZONE_TYPES
            and z.get("is_enabled", True)
            and len(z.get("polygon", [])) >= 3
        ]
        has_alert_zones = len(alert_zones) > 0
        weapon_zones = [
            z for z in self.zones
            if z.get("zone_type") == "weapons_scan"
            and z.get("is_enabled", True)
            and len(z.get("polygon", [])) >= 3
        ]
        safety_zones = [
            z for z in self.zones
            if z.get("zone_type") == "smoke_fire_zone"
            and z.get("is_enabled", True)
            and len(z.get("polygon", [])) >= 3
        ]

        for box in result.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            x1, y1, x2, y2 = box.xyxy[0].tolist()

            cx = ((x1 + x2) / 2) / w
            cy = ((y1 + y2) / 2) / h
            class_name = result.names.get(cls_id, "unknown")
            bbox = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}

            # Skip person/vehicle detections that overlap with a TV/screen
            if class_name in self.DETECT_ALL_CLASSES and self._is_on_screen(
                (x1 / w, y1 / h, x2 / w, y2 / h)
            ):
                self.trace.emit_throttled(
                    f"screen:{class_name}", 10.0, "rule",
                    f"ignored {class_name} {conf:.2f}: inside a TV/monitor area, not a real {class_name}",
                )
                continue

            # Record detection for heatmap (person class only)
            if class_name == "person":
                record_detection(
                    self.redis_client, self.tenant_id, self.camera_id, cx, cy
                )

            # 0. Smoke/fire detection (always, regardless of zones)
            if class_name in self.SAFETY_CLASSES:
                matching_safety_zones = [
                    zone
                    for zone in safety_zones
                    if point_in_polygon(cx, cy, zone["polygon"])
                ]
                if not safety_zones:
                    matching_safety_zones = [None]
                for zone in matching_safety_zones:
                    self._trigger_alert(
                        frame=frame,
                        alert_type="smoke_fire",
                        class_name=class_name,
                        confidence=conf,
                        bbox=bbox,
                        zone_id=zone.get("id") if zone else None,
                    )

            # 1. Zone intrusions (only real polygon zones, not counting lines)
            if class_name in self.DETECT_ALL_CLASSES:
                for zone in alert_zones:
                    if point_in_polygon(cx, cy, zone["polygon"]):
                        self._trigger_alert(
                            frame=frame,
                            alert_type="intrusion",
                            class_name=class_name,
                            confidence=conf,
                            bbox=bbox,
                            zone_id=zone.get("id"),
                        )

            # 2. Weapon detection (always, regardless of zones)
            if class_name in self.ALERT_ANY_CLASSES:
                matching_weapon_zones = [
                    zone
                    for zone in weapon_zones
                    if point_in_polygon(cx, cy, zone["polygon"])
                ]
                if not weapon_zones:
                    matching_weapon_zones = [None]
                for zone in matching_weapon_zones:
                    self._trigger_alert(
                        frame=frame,
                        alert_type="weapon",
                        class_name=class_name,
                        confidence=conf,
                        bbox=bbox,
                        zone_id=zone.get("id") if zone else None,
                    )

            # 3. Detect-all mode: alert on any person/vehicle when no alert zones
            elif self.detect_all and class_name in self.DETECT_ALL_CLASSES and not has_alert_zones:
                self._trigger_alert(
                    frame=frame,
                    alert_type="detection",
                    class_name=class_name,
                    confidence=conf,
                    bbox=bbox,
                    zone_id=None,
                )

    def _track_and_count(self, frame: np.ndarray, result) -> None:
        """Feed detections into tracker and count people by appearance.

        Uses a hybrid approach:
        - If entry_line zones exist: count directional line crossings
        - Always: count people by track appearance/disappearance as fallback
        """
        if result.boxes is None or len(result.boxes) == 0:
            prev_info = {
                tid: (t.class_name, t.timestamps[0] if t.timestamps else None)
                for tid, t in self.tracker.tracks.items()
            }
            prev_tracks = set(prev_info)
            self.tracker.update([])
            # Check for disappeared person tracks
            for tid in prev_tracks - set(self.tracker.tracks.keys()):
                cls, first_seen = prev_info[tid]
                seen = f" after {time.monotonic() - first_seen:.1f}s" if first_seen else ""
                self.trace.emit("track", f"track #{tid} {cls} left the scene{seen}", track=tid, cls=cls)
                if tid in self._active_person_tracks:
                    self._active_person_tracks.discard(tid)
                    self._exited_count += 1
            return

        h, w = frame.shape[:2]

        detections = []
        for box in result.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            x1, y1, x2, y2 = box.xyxy[0].tolist()
            class_name = result.names.get(cls_id, "unknown")
            cx = ((x1 + x2) / 2) / w
            cy = ((y1 + y2) / 2) / h

            # Skip people on TV screens — don't count them
            if class_name == "person" and self._is_on_screen(
                (x1 / w, y1 / h, x2 / w, y2 / h)
            ):
                continue

            detections.append({
                "cx": cx, "cy": cy,
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "class_name": class_name, "confidence": conf,
            })

        prev_track_ids = set(self.tracker.tracks.keys())
        prev_tracks = {
            tid: (t.class_name, t.timestamps[0] if t.timestamps else None)
            for tid, t in self.tracker.tracks.items()
        }
        tracks = self.tracker.update(detections)
        curr_track_ids = set(self.tracker.tracks.keys())
        for track in tracks:
            if track.track_id not in prev_track_ids:
                cx, cy = track.centroid
                self.trace.emit(
                    "track",
                    f"track #{track.track_id} {track.class_name} appeared at "
                    f"({cx:.2f}, {cy:.2f})",
                    track=track.track_id, cls=track.class_name,
                )
        for tid in prev_track_ids - curr_track_ids:
            cls, first_seen = prev_tracks.get(tid, ("object", None))
            seen = f" after {time.monotonic() - first_seen:.1f}s" if first_seen else ""
            self.trace.emit("track", f"track #{tid} {cls} left the scene{seen}", track=tid, cls=cls)

        # --- Appearance-based counting (always active) ---
        # Daily reset
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._count_reset_date:
            self._entered_count = 0
            self._exited_count = 0
            self._active_person_tracks.clear()
            self._count_reset_date = today

        # New person tracks = entered
        for track in tracks:
            if track.class_name == "person" and track.track_id not in self._active_person_tracks:
                self._active_person_tracks.add(track.track_id)
                self._entered_count += 1

        # Disappeared person tracks = exited
        disappeared = prev_track_ids - curr_track_ids
        for tid in disappeared:
            if tid in self._active_person_tracks:
                self._active_person_tracks.discard(tid)
                self._exited_count += 1

        # Current person count = active person tracks
        current_persons = sum(1 for t in tracks if t.class_name == "person")

        # --- Line-crossing counting (if entry lines exist) ---
        entry_lines = [z for z in self.zones if z.get("zone_type") == "entry_line"]
        if entry_lines:
            self.people_counter.process_tracks(tracks, entry_lines)

        if entry_lines:
            self._appearance_counts = {
                **self.people_counter.get_counts(),
                "counting_mode": "line_crossing",
            }
        else:
            self._appearance_counts = {
                "entered_today": self._entered_count,
                "exited_today": self._exited_count,
                "currently_inside": current_persons,
                "counting_mode": "presence",
            }

    def _publish_people_count(self) -> None:
        """Publish people count to Redis every 2 seconds.

        Uses appearance-based counting (track creation/expiry) as the
        primary source. Line-crossing counts are used when available
        and higher than appearance counts (better directional accuracy).
        """
        now = time.monotonic()
        if now - self._last_count_publish < 2:
            return
        self._last_count_publish = now

        try:
            # Use appearance-based counts as primary
            counts = getattr(self, '_appearance_counts', None)
            if counts is None:
                counts = self.people_counter.get_counts()
            self.redis_client.set(
                f"sentinel:tenant:{self.tenant_id}:people_count:{self.camera_id}",
                json.dumps(counts),
                ex=30,
            )
        except Exception:
            pass  # non-critical

    def _trigger_alert(
        self,
        frame: np.ndarray,
        alert_type: str,
        class_name: str,
        confidence: float,
        bbox: dict,
        zone_id: int | None,
    ) -> None:
        zone_label = f" in zone {zone_id}" if zone_id is not None else ""
        if self.alert_engine.should_suppress(self.camera_id, alert_type, zone_id):
            self.trace.emit_throttled(
                f"suppressed:{alert_type}:{zone_id}", 15.0, "rule",
                f"{alert_type}: {class_name} {confidence:.2f}{zone_label} matches, "
                "but an identical alert was raised recently, so it is suppressed",
                alert_type=alert_type, zone_id=zone_id,
            )
            return

        original_alert_type = alert_type
        severity = self.alert_engine.classify_severity(alert_type)
        self.alert_engine.record_alert(self.camera_id)
        if self.alert_engine.is_flooding(self.camera_id):
            alert_type = "multiple_incidents"

        source_event_id = uuid.uuid4().hex
        clip_path, thumb_path = None, None
        if self.save_clips:
            clip_path, thumb_path = self.recorder.trigger_recording(
                frame,
                source_event_id,
            )

        alert_data = {
            "source_event_id": source_event_id,
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "zone_id": zone_id,
            "alert_type": alert_type,
            "original_alert_type": original_alert_type,
            "severity": severity,
            "confidence": confidence,
            "class_name": class_name,
            "bbox": bbox,
            "clip_path": clip_path,
            "thumbnail_path": thumb_path,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        payload = json.dumps(alert_data)
        try:
            self.redis_client.xadd("sentinel:alerts", {"payload": payload})
        except Exception:
            if self._spool_alert(payload):
                logger.error(
                    "Redis unavailable; alert durably spooled for camera %s",
                    self.camera_id,
                )
        else:
            try:
                self._drain_alert_spool()
            except Exception:
                logger.warning(
                    "Could not fully drain the alert outage spool",
                    exc_info=True,
                )
        self.trace.emit(
            "alert",
            f"ALERT {alert_type} ({severity}): {class_name} {confidence:.2f}{zone_label}"
            + (" · recording clip" if clip_path else " · clip saving off"),
            alert_type=alert_type, severity=severity, event=source_event_id,
        )
        logger.info(
            "Alert: %s (%s) on camera %s, class=%s, conf=%.2f",
            alert_type,
            severity,
            self.camera_id,
            class_name,
            confidence,
        )

    def _clip_completed(
        self,
        source_event_ids: set[str],
        clip_path: str,
        thumbnail_path: str,
        duration_s: float,
        size_bytes: int,
        error: str | None,
    ) -> None:
        """Publish durable clip-finalization metadata from the writer thread."""
        digest = None
        if error is None and size_bytes > 0:
            try:
                hasher = hashlib.sha256()
                with Path(clip_path).open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        hasher.update(chunk)
                digest = hasher.hexdigest()
            except OSError:
                logger.exception(
                    "Could not calculate evidence digest for %s",
                    Path(clip_path).name,
                )
                error = "Evidence digest could not be calculated"
        for source_event_id in source_event_ids:
            payload = json.dumps(
                {
                    "event_kind": "clip_finalized",
                    "source_event_id": source_event_id,
                    "tenant_id": self.tenant_id,
                    "camera_id": self.camera_id,
                    "clip_path": clip_path,
                    "thumbnail_path": thumbnail_path,
                    "duration_s": duration_s,
                    "size_bytes": size_bytes,
                    "sha256": digest,
                    "error": error,
                }
            )
            try:
                self.redis_client.xadd("sentinel:alerts", {"payload": payload})
            except Exception:
                if self._spool_alert(payload):
                    logger.error(
                        "Redis unavailable; clip finalization durably spooled "
                        "for camera %s",
                        self.camera_id,
                    )

    def _spool_alert(self, payload: str) -> bool:
        """Append one event without racing the recorder completion thread."""
        encoded = (payload.replace("\n", "") + "\n").encode("utf-8")
        with self._alert_spool_lock:
            current_size = sum(
                path.stat().st_size if path.is_file() else 0
                for path in (self._alert_spool, self._alert_spool_draining)
            )
            if current_size + len(encoded) > _SPOOL_LIMIT_BYTES:
                self._spool_overflow_count += 1
                if self._spool_overflow_count == 1 or (
                    self._spool_overflow_count % 100 == 0
                ):
                    logger.critical(
                        "Alert outage spool is full for camera %s; "
                        "%s events could not be persisted",
                        self.camera_id,
                        self._spool_overflow_count,
                    )
                return False
            try:
                with self._alert_spool.open("ab") as spool:
                    spool.write(encoded)
                    spool.flush()
                    os.fsync(spool.fileno())
            except OSError:
                logger.critical(
                    "Alert outage spool write failed for camera %s",
                    self.camera_id,
                    exc_info=True,
                )
                return False
            return True

    def _drain_alert_spool(self) -> None:
        """Drain a bounded rotated segment with at-least-once semantics."""
        if not self._alert_spool_lock.acquire(blocking=False):
            return
        try:
            if (
                not self._alert_spool_draining.is_file()
                and self._alert_spool.is_file()
            ):
                os.replace(self._alert_spool, self._alert_spool_draining)
            if not self._alert_spool_draining.is_file():
                return

            payloads: list[str] = []
            with self._alert_spool_draining.open(
                "r", encoding="utf-8"
            ) as source:
                for _ in range(_SPOOL_DRAIN_BATCH):
                    line = source.readline()
                    if not line:
                        break
                    payloads.append(line.rstrip("\r\n"))
            if not payloads:
                self._alert_spool_draining.unlink(missing_ok=True)
                return

            # Do not alter the segment until the entire batch is accepted.
            # Replaying after a connection ambiguity is safe because alert
            # events carry idempotency IDs and clip finalization is idempotent.
            for payload in payloads:
                self.redis_client.xadd(
                    "sentinel:alerts", {"payload": payload}
                )

            temporary = self._alert_spool_draining.with_suffix(".tmp")
            with self._alert_spool_draining.open(
                "r", encoding="utf-8"
            ) as source, temporary.open(
                "w", encoding="utf-8", newline="\n"
            ) as destination:
                for _ in range(len(payloads)):
                    source.readline()
                for line in source:
                    destination.write(line)
                destination.flush()
                os.fsync(destination.fileno())
            if temporary.stat().st_size:
                os.replace(temporary, self._alert_spool_draining)
            else:
                temporary.unlink(missing_ok=True)
                self._alert_spool_draining.unlink(missing_ok=True)
            self._spool_overflow_count = 0
        finally:
            self._alert_spool_lock.release()
