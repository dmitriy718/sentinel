"""Detection pipeline — camera capture -> YOLO inference -> alerts.

Uses OpenCV capture + Ultralytics YOLO for Sub-Project 2.
DeepStream integration comes in a later optimization pass.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import cv2
import numpy as np
import redis

from sentinel.alert_engine import AlertEngine
from sentinel.config import SentinelConfig
from sentinel.inference.counter import PeopleCounter
from sentinel.inference.engine import ModelManager
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.tracker import CentroidTracker
from sentinel.inference.zones import point_in_polygon
from sentinel.services.heatmap import record_detection

logger = logging.getLogger("sentinel.inference.pipeline")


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

    def __init__(
        self,
        camera_id: int,
        tenant_id: int,
        source_uri: str,
        source_type: str,
        config: SentinelConfig,
        zones: list[dict] | None = None,
        model_name: str = "yolov8s",
        save_clips: bool = True,
        detect_all: bool = True,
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

        self.model_manager = ModelManager(config.storage.models_dir)
        self.alert_engine = AlertEngine()
        self.recorder = ClipRecorder(
            clips_dir=config.storage.clips_dir,
            tenant_id=tenant_id,
            camera_id=camera_id,
        )
        self.redis_client = redis.Redis.from_url(config.redis.url)
        self.tracker = CentroidTracker(max_disappeared=5.0, iou_threshold=0.15)
        self.people_counter = PeopleCounter()
        self._model = None
        self._model_name = model_name
        self._last_heartbeat = 0.0
        self._last_count_publish = 0.0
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

        engine_path = self.model_manager.get_engine_path(self._model_name, "fp16")
        if engine_path.exists():
            logger.info(f"Loading TensorRT engine: {engine_path}")
            self._model = YOLO(str(engine_path), task="detect")
        else:
            pt_path = self.model_manager.get_pt_path(self._model_name)
            if pt_path.exists():
                logger.info(f"Loading PyTorch model: {pt_path}")
                self._model = YOLO(str(pt_path))
            else:
                logger.info(f"Downloading {self._model_name}...")
                self._model = YOLO(f"{self._model_name}.pt")

    def _open_camera(self) -> cv2.VideoCapture:
        if self.source_type == "usb":
            try:
                idx = int(self.source_uri.replace("/dev/video", ""))
            except ValueError:
                idx = 0
            cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
        elif self.source_type == "rtsp":
            cap = cv2.VideoCapture(self.source_uri)
        elif self.source_type == "csi":
            gst = (
                "nvarguscamerasrc ! "
                "video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
                "nvvideoconvert ! video/x-raw,format=BGRx ! "
                "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
            )
            cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
        else:
            cap = cv2.VideoCapture(self.source_uri)

        if not cap.isOpened():
            raise RuntimeError(f"Cannot open camera: {self.source_uri}")
        return cap

    def run(self) -> None:
        """Run the detection loop (blocking)."""
        self._load_model()
        cap = self._open_camera()
        self.running = True
        logger.info(f"Pipeline started for camera {self.camera_id}")

        try:
            while self.running:
                ret, frame = cap.read()
                if not ret:
                    logger.warning(f"Camera {self.camera_id}: frame read failed, retrying...")
                    time.sleep(1)
                    cap.release()
                    try:
                        cap = self._open_camera()
                    except RuntimeError:
                        time.sleep(5)
                        continue
                    continue

                self.recorder.feed_frame(frame)

                results = self._model(
                    frame, verbose=False, conf=self.config.inference.confidence_threshold
                )

                # Draw detections on frame and publish for live view
                annotated = frame.copy()
                if results and len(results) > 0:
                    h, w = frame.shape[:2]
                    self._update_screen_boxes(results[0], w, h)
                    self._process_detections(frame, results[0])
                    self._track_and_count(frame, results[0])
                    annotated = self._draw_detections(frame, results[0])

                self._publish_frame(annotated)
                self._publish_people_count()
                self._heartbeat()

        except Exception as e:
            logger.error(f"Pipeline error: {e}", exc_info=True)
        finally:
            cap.release()
            self.running = False
            logger.info(f"Pipeline stopped for camera {self.camera_id}")

    def stop(self):
        self.running = False

    def _publish_frame(self, frame: np.ndarray) -> None:
        """Encode frame as JPEG and publish to Redis for live view streaming."""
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
            toggle = self.redis_client.get("sentinel:config:save_clips")
            if toggle is not None:
                self.save_clips = toggle == b"1"
            toggle = self.redis_client.get("sentinel:config:detect_all")
            if toggle is not None:
                self.detect_all = toggle == b"1"
        except Exception:
            pass

        h, w = frame.shape[:2]

        # Separate alert zones (polygons) from counting zones (entry lines)
        # Entry lines are for people counting, not for triggering alerts
        alert_zones = [
            z for z in self.zones
            if z.get("zone_type") != "entry_line"
            and z.get("is_enabled", True)
            and len(z.get("polygon", [])) >= 3
        ]
        has_alert_zones = len(alert_zones) > 0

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
                continue

            # Record detection for heatmap (person class only)
            if class_name == "person":
                record_detection(self.redis_client, self.camera_id, cx, cy)

            # 0. Smoke/fire detection (always, regardless of zones)
            if class_name in self.SAFETY_CLASSES:
                self._trigger_alert(
                    frame=frame,
                    alert_type="smoke_fire",
                    class_name=class_name,
                    confidence=conf,
                    bbox=bbox,
                    zone_id=None,
                )

            # 1. Zone intrusions (only real polygon zones, not counting lines)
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
                self._trigger_alert(
                    frame=frame,
                    alert_type="weapon",
                    class_name=class_name,
                    confidence=conf,
                    bbox=bbox,
                    zone_id=None,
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
            prev_tracks = set(self.tracker.tracks.keys())
            self.tracker.update([])
            # Check for disappeared person tracks
            for tid in prev_tracks - set(self.tracker.tracks.keys()):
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
        tracks = self.tracker.update(detections)
        curr_track_ids = set(self.tracker.tracks.keys())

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

        # Store appearance-based counts for publishing
        self._appearance_counts = {
            "entered_today": self._entered_count,
            "exited_today": self._exited_count,
            "currently_inside": current_persons,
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
            else:
                # If line-crossing gave higher enter/exit, use those
                lc = self.people_counter.get_counts()
                if lc["entered_today"] > counts["entered_today"]:
                    counts["entered_today"] = lc["entered_today"]
                if lc["exited_today"] > counts["exited_today"]:
                    counts["exited_today"] = lc["exited_today"]

            self.redis_client.set(
                f"sentinel:people_count:{self.camera_id}",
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
        if self.alert_engine.should_suppress(self.camera_id, alert_type, zone_id):
            return

        self.alert_engine.record_alert(self.camera_id)
        if self.alert_engine.is_flooding(self.camera_id):
            alert_type = "multiple_incidents"

        severity = self.alert_engine.classify_severity(alert_type)

        clip_path, thumb_path = None, None
        if self.save_clips:
            clip_path, thumb_path = self.recorder.trigger_recording(frame)

        alert_data = {
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "zone_id": zone_id,
            "alert_type": alert_type,
            "severity": severity,
            "confidence": confidence,
            "class_name": class_name,
            "bbox": bbox,
            "clip_path": clip_path,
            "thumbnail_path": thumb_path,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        self.redis_client.publish("sentinel:alerts", json.dumps(alert_data))
        logger.info(
            f"Alert: {alert_type} ({severity}) on camera {self.camera_id}, "
            f"class={class_name}, conf={confidence:.2f}"
        )
