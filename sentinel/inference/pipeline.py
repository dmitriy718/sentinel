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
from sentinel.inference.counter import PeopleCounter
from sentinel.inference.engine import ModelManager
from sentinel.inference.live import (
    LiveOutput,
    TrackKinematics,
    TrackView,
    build_alert_event,
    build_perception_packet,
)
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.trace import InferenceTrace
from sentinel.inference.bytetrack import ByteTracker
from sentinel.inference.tracker import CentroidTracker
from sentinel.inference.zones import point_in_3d_zone
from sentinel.services.heatmap import record_detection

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
        tamper_stage=None,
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
            provenance_callback=self._on_clip_provenance,
        )
        if config.inference.tracker == "centroid":
            self.tracker = CentroidTracker(max_disappeared=5.0, iou_threshold=0.15)
        else:
            low_conf = min(
                float(config.inference.tracker_low_threshold),
                float(config.inference.confidence_threshold),
            )
            self.tracker = ByteTracker(
                high_threshold=float(config.inference.confidence_threshold),
                low_threshold=low_conf,
                max_disappeared=5.0,
                match_iou=0.15,
            )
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
        # AI Vision live view: perception packets go to redis-transient (set
        # by the runtime; None disables live publishing).
        self.live: LiveOutput | None = None
        self._kinematics = TrackKinematics()
        self._local_seq = 0
        self._frame_seq: int | None = None
        self._frame_ts: float = 0.0
        self._last_infer_at: float | None = None
        self._ai_fps = 0.0
        # Shared GPU tensor bus (optional, attached by runtime or caller)
        self.gpu_bus = None
        # Shared GPU face stage, attached by the inference runtime (None = off).
        self.face_stage = None
        # Shared GPU Early Warning pattern stage, attached by the runtime (None = off).
        self.pattern_stage = None
        # Optional ORT-CUDA GOP DCT forensic head, attached by runtime (None = off).
        self.gop_forensics = None
        # Optional F4.03 GPU optical tamper monitor + shared calm coalescer + F4.06 depth stage
        self.tamper_stage = tamper_stage
        self.quiet_coalescer = None
        self.depth_stage = None
        self._last_gop_forensic_score: float | None = None
        self._loaded_model_sha256: str | None = None
        self._loaded_trt_hmac: str | None = None
        self._pattern_event_ids: set[str] = set()
        self._pattern_clip_lock = threading.Lock()

    def _detector_conf(self) -> float:
        if self.config.inference.tracker == "bytetrack":
            return min(
                float(self.config.inference.tracker_low_threshold),
                float(self.config.inference.confidence_threshold),
            )
        return float(self.config.inference.confidence_threshold)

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
                if float(box.conf[0]) < self.config.inference.confidence_threshold:
                    continue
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
        self._loaded_model_sha256 = self.model_manager.calculate_sha256(model_path)
        if model_path.suffix == ".engine":
            from sentinel.inference.tensorrt_builder import (  # noqa: PLC0415
                engine_hmac_sidecar_path,
                verify_engine_hmac,
            )

            if (
                engine_hmac_sidecar_path(model_path).is_file()
                or os.environ.get("SENTINEL_REQUIRE_TRT_HMAC") == "1"
            ):
                hmac_rec = verify_engine_hmac(model_path)
                self._loaded_trt_hmac = str(hmac_rec["hmac_sha256"])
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

    def run(self) -> None:
        """Run the detection loop for this camera alone (blocking).

        A :class:`CaptureReader` thread reads the camera continuously and
        keeps only the newest frame, so inference never processes a stale
        frame and live viewers get source-rate video.
        """
        from sentinel.inference.live import (
            CaptureReader,
            EncodeBudget,
            LiveDemand,
            LiveOutput,
            LiveSettings,
            TransientPublisher,
        )
        from sentinel.utils.transient_redis import get_transient_redis

        self.running = True
        if self.tamper_stage is None and bool(
            getattr(getattr(self.config, "tamper", None), "enabled", False)
        ):
            from sentinel.inference.tamper_cuda import TamperForensicsStage  # noqa: PLC0415

            self.tamper_stage = TamperForensicsStage.from_config(self.config)
        settings = LiveSettings.from_config(self.config)
        factory = lambda: get_transient_redis(self.config)  # noqa: E731
        demand = LiveDemand(factory)
        publisher = TransientPublisher(factory)
        self.live = LiveOutput(publisher, demand)
        demand.register(self.camera_id)
        demand.start()
        reader = CaptureReader(
            self.camera_id,
            self.source_uri,
            self.source_type,
            settings=settings,
            demand=demand,
            budget=EncodeBudget(settings.encode_budget_fps),
            publisher=publisher,
        )
        reader.start()
        last_seq = 0

        try:
            self._load_model()
            logger.info("Pipeline started for camera %s", self.camera_id)
            while self.running:
                captured = reader.take_new(last_seq)
                if captured is None:
                    self._interruptible_wait(0.005)
                    continue
                last_seq = captured.seq
                det_input = self.build_detector_input(captured, seq=captured.seq)
                results = self._model(
                    det_input,
                    verbose=False,
                    conf=self._detector_conf(),
                    imgsz=self.config.inference.input_size,
                    quantize=16 if self._use_half else None,
                    device=self._gpu.device_index,
                )

                if results:
                    self.process_result(
                        getattr(captured, "_cpu_bgr", None)
                        if hasattr(captured, "_cpu_bgr")
                        else captured.frame,
                        results[0],
                        seq=captured.seq,
                        capture_ts=captured.ts,
                        gpu_rgb_chw=getattr(captured, "gpu_rgb_chw", None),
                        captured=captured,
                    )

        except Exception:
            logger.exception("Pipeline failed for camera %s", self.camera_id)
            raise
        finally:
            reader.stop()
            reader.join(timeout=10)
            demand.stop()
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

    def _gpu_decode_enabled(self) -> bool:
        backend = str(getattr(self.config.inference, "decode_backend", "auto")).strip().lower()
        return backend not in {"cpu", "opencv_cpu"}

    def prepare_gpu_tensor(
        self,
        captured_or_tensor,
        *,
        gpu_rgb_chw=None,
        seq: int | None = None,
    ):
        """Ingest a GPU RGB CHW surface through privacy masks & ``gpu_bus`` with zero D2H copies."""
        tensor = (
            gpu_rgb_chw
            if gpu_rgb_chw is not None
            else getattr(captured_or_tensor, "gpu_rgb_chw", captured_or_tensor)
        )
        if tensor is None or not self._gpu_decode_enabled():
            return None
        if self.gpu_bus is None:
            return tensor
        existing = self.gpu_bus.get_frame_rgb_gpu(self.camera_id, expected_seq=seq)
        if existing is not None:
            return existing
        return self.gpu_bus.ingest_dlpack(
            self.camera_id,
            tensor,
            pix_fmt="rgb",
            seq=seq,
        )

    def build_detector_input(
        self,
        captured_or_frame,
        *,
        gpu_rgb_chw=None,
        seq: int | None = None,
    ):
        """Return a GPU tensor batch when GPU decode is active, else lazily materialize CPU BGR."""
        tensor = (
            gpu_rgb_chw
            if gpu_rgb_chw is not None
            else getattr(captured_or_frame, "gpu_rgb_chw", None)
        )
        if tensor is not None and self._gpu_decode_enabled():
            masked = self.prepare_gpu_tensor(
                captured_or_frame, gpu_rgb_chw=tensor, seq=seq
            )
            if self.gpu_bus is not None and hasattr(self.gpu_bus, "prepare_yolo_batch"):
                return self.gpu_bus.prepare_yolo_batch(
                    [self.camera_id],
                    imgsz=self.config.inference.input_size,
                    fp16=bool(getattr(self, "_use_half", False)),
                )
            # Keep tensor strictly on its current device (no D2H copy).
            import torch
            import torch.nn.functional as f_nn

            size = int(self.config.inference.input_size)
            _, h, w = masked.shape
            scale = min(size / max(1, int(h)), size / max(1, int(w)))
            nh = max(1, int(round(h * scale)))
            nw = max(1, int(round(w * scale)))
            resized = f_nn.interpolate(
                masked.unsqueeze(0).to(dtype=torch.float32),
                size=(nh, nw),
                mode="bilinear",
                align_corners=False,
            ).squeeze(0)
            canvas = torch.full(
                (3, size, size), 114.0, dtype=torch.float32, device=masked.device
            )
            pad_y = (size - nh) // 2
            pad_x = (size - nw) // 2
            canvas[:, pad_y : pad_y + nh, pad_x : pad_x + nw] = resized
            dtype = torch.float16 if getattr(self, "_use_half", False) else torch.float32
            return (canvas / 255.0).clamp_(0.0, 1.0).to(dtype=dtype).unsqueeze(0).contiguous()
        if hasattr(captured_or_frame, "ensure_cpu_bgr"):
            return captured_or_frame.ensure_cpu_bgr()
        if hasattr(captured_or_frame, "frame"):
            return captured_or_frame.frame
        return captured_or_frame

    def process_result(
        self,
        frame: np.ndarray | None,
        result,
        *,
        infer_ms: float | None = None,
        device: str = "GPU",
        seq: int | None = None,
        capture_ts: float | None = None,
        gpu_rgb_chw=None,
        captured=None,
    ) -> None:
        """Process one externally or locally inferred frame for this camera.

        ``seq``/``capture_ts`` identify the captured frame so live perception
        packets reference exactly the video frame they describe. When
        ``gpu_rgb_chw`` (or a ``CapturedGPUFrame``) is supplied and
        ``decode_backend != "opencv_cpu"``, frames stay on GPU through the
        privacy mask and tensor bus and only materialize host BGR lazily if a
        CPU-only consumer requires it.
        """
        if captured is None and hasattr(frame, "gpu_rgb_chw") and hasattr(frame, "ensure_cpu_bgr"):
            captured = frame
            if gpu_rgb_chw is None:
                gpu_rgb_chw = captured.gpu_rgb_chw
            frame = getattr(captured, "_cpu_bgr", None)
        elif gpu_rgb_chw is None and captured is not None:
            gpu_rgb_chw = getattr(captured, "gpu_rgb_chw", None)

        if seq is None:
            self._local_seq += 1
            seq = self._local_seq
        self._frame_seq = int(seq)
        self._frame_ts = float(capture_ts) if capture_ts is not None else time.time()
        now = time.monotonic()
        if self._last_infer_at is not None:
            interval = now - self._last_infer_at
            if interval > 0:
                instant = 1.0 / interval
                self._ai_fps = instant if self._ai_fps == 0 else self._ai_fps * 0.8 + instant * 0.2
        self._last_infer_at = now

        gpu_tensor = (
            self.prepare_gpu_tensor(captured, gpu_rgb_chw=gpu_rgb_chw, seq=self._frame_seq)
            if gpu_rgb_chw is not None and self._gpu_decode_enabled()
            else None
        )

        cpu_frame_box = [frame]

        def _get_cpu_frame():
            if cpu_frame_box[0] is not None:
                return cpu_frame_box[0]
            if captured is not None and hasattr(captured, "ensure_cpu_bgr"):
                cpu_frame_box[0] = captured.ensure_cpu_bgr()
                return cpu_frame_box[0]
            if gpu_tensor is not None:
                bgr = gpu_tensor[[2, 1, 0]].permute(1, 2, 0).contiguous().detach().to("cpu").numpy()
                cpu_frame_box[0] = bgr
                return bgr
            return None

        if gpu_tensor is not None and hasattr(gpu_tensor, "shape") and len(gpu_tensor.shape) == 3:
            h, w = int(gpu_tensor.shape[1]), int(gpu_tensor.shape[2])
        else:
            cpu_f = _get_cpu_frame()
            h, w = cpu_f.shape[:2]

        if self.tamper_stage is not None:
            tamper_input = gpu_tensor if gpu_tensor is not None else _get_cpu_frame()
            t_res = self.tamper_stage.analyze(
                self.camera_id,
                tamper_input,
                ts=capture_ts,
            )
            if t_res.is_tampered and t_res.confirmed and t_res.emit_alert:
                self.trace.emit_throttled(
                    f"tamper:{t_res.tamper_type}",
                    30.0,
                    "tamper",
                    (
                        f"optical tamper confirmed: {t_res.tamper_type} "
                        f"(ssim={t_res.ssim_ref:.2f}, lap_var={t_res.laplacian_var:.1f}, "
                        f"entropy={t_res.entropy_bits:.2f}, dev={t_res.device_used}, "
                        f"{t_res.latency_ms:.2f}ms)"
                    ),
                )
                self._trigger_alert(
                    frame=cpu_frame_box[0],
                    alert_type="camera_tamper",
                    class_name=t_res.tamper_type,
                    confidence=1.0,
                    bbox={"x1": 0.0, "y1": 0.0, "x2": float(w), "y2": float(h)},
                    zone_id=None,
                    frame_getter=_get_cpu_frame,
                    metadata={
                        "tamper_kind": t_res.tamper_type,
                        "tamper_severity": t_res.severity,
                        "laplacian_var": t_res.laplacian_var,
                        "entropy": t_res.entropy_bits,
                        "ssim": t_res.ssim_ref,
                        "mean_shift": t_res.mean_shift,
                        "device_used": t_res.device_used,
                        "latency_ms": t_res.latency_ms,
                        "reason": t_res.reason,
                    },
                )
        self._trace_detections(result, infer_ms=infer_ms, device=device)
        frame_started = time.monotonic()
        has_annexb = bool(getattr(captured, "annexb_packets", None))
        if cpu_frame_box[0] is not None:
            self.recorder.feed_frame(cpu_frame_box[0])
        elif self.save_clips and not has_annexb:
            self.recorder.feed_frame(_get_cpu_frame())
        self._update_screen_boxes(result, w, h)
        self._track_and_count(cpu_frame_box[0], result, frame_hw=(h, w))
        self._process_detections(
            cpu_frame_box[0], result, frame_hw=(h, w), frame_getter=_get_cpu_frame
        )
        if self.face_stage is not None:
            self._run_face_stage(_get_cpu_frame(), frame_started)
        pt_layer = (
            self._run_pattern_stage(_get_cpu_frame(), result)
            if self.pattern_stage is not None
            else None
        )
        self._publish_perception(w, h, infer_ms, pt=pt_layer)
        self._publish_people_count()
        self._heartbeat()

    def _publish_perception(
        self, width: int, height: int, infer_ms: float | None, *, pt: dict | None = None
    ) -> None:
        """Publish the live perception packet for the current frame (if watched)."""
        min_conf = self.config.inference.confidence_threshold
        current = [t for t in self.tracker.current() if t.confidence >= min_conf]
        now = time.monotonic()
        views = []
        for track in current:
            x1, y1, x2, y2 = track.bbox
            vx, vy = self._kinematics.update(
                track.track_id, (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, self._frame_ts
            )
            views.append(
                TrackView(
                    track_id=track.track_id,
                    class_name=track.class_name,
                    score=track.confidence,
                    box=(x1, y1, x2, y2),
                    age_s=max(0.0, now - track.created_at),
                    velocity=(vx, vy),
                )
            )
        self._kinematics.prune(self.tracker.tracks.keys())
        if self.live is None or not self.live.watched(self.camera_id):
            return
        packet = build_perception_packet(
            seq=self._frame_seq or 0,
            ts=self._frame_ts,
            width=width,
            height=height,
            infer_ms=infer_ms,
            ai_fps=self._ai_fps,
            tracks=views,
            zones=self.zones,
            pt=pt,
        )
        self.live.publish_packet(self.camera_id, packet)

    def _track_for_bbox(self, bbox: dict, class_name: str) -> int | None:
        """Return the id of the current track that best matches an alert box."""
        from sentinel.inference.tracker import _iou

        box = (bbox["x1"], bbox["y1"], bbox["x2"], bbox["y2"])
        best_id, best_iou = None, 0.3
        for track in self.tracker.current():
            if track.class_name != class_name:
                continue
            overlap = _iou(track.bbox, box)
            if overlap > best_iou:
                best_id, best_iou = track.track_id, overlap
        return best_id

    def _run_face_stage(self, frame: np.ndarray, frame_started: float) -> None:
        from sentinel.faces.live import PersonBox

        min_conf = self.config.inference.confidence_threshold
        people = [
            PersonBox(track.track_id, *track.bbox, confidence=0.0)
            for track in self.tracker.tracks.values()
            if track.class_name == "person"
            and track.last_seen >= frame_started
            and track.confidence >= min_conf
        ]
        try:
            self.face_stage.process(
                self.camera_id, self.trace, frame, people, seq=self._frame_seq, capture_ts=self._frame_ts
            )
        except Exception:
            logger.exception("Face stage failed on camera %s", self.camera_id)

    def _run_pattern_stage(self, frame: np.ndarray, result) -> dict | None:
        from sentinel.patterns.catalog import WEAPON_CLASSES

        weapons: list[tuple[str, tuple[float, float, float, float], float]] = []
        boxes = getattr(result, "boxes", None)
        if boxes is not None:
            for box in boxes:
                cls_name = result.names.get(int(box.cls[0]), "unknown")
                if cls_name in WEAPON_CLASSES:
                    x1, y1, x2, y2 = box.xyxy[0].tolist()
                    weapons.append((cls_name, (x1, y1, x2, y2), float(box.conf[0])))
        try:
            pframe = self.pattern_stage.process(
                self.camera_id,
                self.trace,
                frame,
                self.tracker.current(),
                weapons,
                seq=self._frame_seq or 0,
                capture_ts=self._frame_ts,
            )
        except Exception:
            logger.exception("Pattern stage failed on camera %s", self.camera_id)
            return None
        if self.save_clips and pframe.events:
            for ev in pframe.events:
                msg_id = ev.get("msg_id") if isinstance(ev, dict) else None
                if msg_id:
                    with self._pattern_clip_lock:
                        self._pattern_event_ids.add(str(msg_id))
                    self.recorder.trigger_recording(frame, str(msg_id))
        return pframe.pt

    def _trace_detections(self, result, *, infer_ms: float | None, device: str) -> None:
        detections: list[tuple[str, float]] = []
        min_conf = self.config.inference.confidence_threshold
        boxes = getattr(result, "boxes", None)
        if boxes is not None:
            for box in boxes:
                conf = float(box.conf[0])
                if conf >= min_conf:
                    detections.append(
                        (result.names.get(int(box.cls[0]), "unknown"), conf)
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

    def _heartbeat(self) -> None:
        """Mark camera as online in Redis (every 10 seconds)."""
        now = time.monotonic()
        if now - self._last_heartbeat < 10:
            return
        self._last_heartbeat = now
        try:
            self.redis_client.set(
                f"sentinel:heartbeat:{self.camera_id}", "1", ex=30
            )
            self._drain_alert_spool()
        except Exception:
            pass

    def _process_detections(
        self,
        frame: np.ndarray | None,
        result,
        *,
        frame_hw: tuple[int, int] | None = None,
        frame_getter=None,
    ) -> None:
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

        h, w = frame_hw if frame_hw is not None else frame.shape[:2]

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
            if conf < self.config.inference.confidence_threshold:
                continue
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
            world_xyz = getattr(self, "_last_world_xyz", {}).get((round(cx, 2), round(cy, 2))) if hasattr(self, "_last_world_xyz") else None
            if class_name in self.SAFETY_CLASSES:
                matching_safety_zones = [
                    zone
                    for zone in safety_zones
                    if point_in_3d_zone(cx, cy, world_xyz, zone)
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
                        frame_getter=frame_getter,
                    )

            # 1. Zone intrusions (only real polygon zones, not counting lines)
            if class_name in self.DETECT_ALL_CLASSES:
                for zone in alert_zones:
                    if point_in_3d_zone(cx, cy, world_xyz, zone):
                        self._trigger_alert(
                            frame=frame,
                            alert_type="intrusion",
                            class_name=class_name,
                            confidence=conf,
                            bbox=bbox,
                            zone_id=zone.get("id"),
                            frame_getter=frame_getter,
                        )

            # 2. Weapon detection (always, regardless of zones)
            if class_name in self.ALERT_ANY_CLASSES:
                matching_weapon_zones = [
                    zone
                    for zone in weapon_zones
                    if point_in_3d_zone(cx, cy, world_xyz, zone)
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
                        frame_getter=frame_getter,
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
                    frame_getter=frame_getter,
                )

    def _track_and_count(
        self,
        frame: np.ndarray | None,
        result,
        *,
        frame_hw: tuple[int, int] | None = None,
    ) -> None:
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
            self.tracker.update([], capture_ts=self._frame_ts)
            # Check for disappeared person tracks
            for tid in prev_tracks - set(self.tracker.tracks.keys()):
                cls, first_seen = prev_info[tid]
                seen = f" after {time.monotonic() - first_seen:.1f}s" if first_seen else ""
                self.trace.emit("track", f"track #{tid} {cls} left the scene{seen}", track=tid, cls=cls)
                if tid in self._active_person_tracks:
                    self._active_person_tracks.discard(tid)
                    self._exited_count += 1
            return

        h, w = frame_hw if frame_hw is not None else frame.shape[:2]

        detections = []
        min_track_conf = self._detector_conf()
        for box in result.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            if conf < min_track_conf:
                continue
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
        tracks = self.tracker.update(detections, capture_ts=self._frame_ts)
        if getattr(self.tracker, "last_greedy_fallbacks", 0) > 0:
            self.trace.emit_throttled(
                "track:greedy_fallback",
                15.0,
                "track",
                f"tracker switched to greedy matching for {self.tracker.last_greedy_fallbacks} dense cluster(s)",
            )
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
        frame: np.ndarray | None,
        alert_type: str,
        class_name: str,
        confidence: float,
        bbox: dict,
        zone_id: int | None,
        *,
        frame_getter=None,
        metadata: dict | None = None,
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
            clip_frame = frame if frame is not None else (frame_getter() if frame_getter is not None else None)
            clip_path, thumb_path = self.recorder.trigger_recording(
                clip_frame,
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
        if metadata is not None:
            alert_data["metadata"] = dict(metadata)

        track_id = self._track_for_bbox(bbox, class_name)
        payload = json.dumps(alert_data)
        if self.live is not None:
            zone_name = next(
                (z.get("name") for z in self.zones if z.get("id") == zone_id and zone_id is not None),
                None,
            )
            self.live.publish_packet(
                self.camera_id,
                build_alert_event(
                    seq=self._frame_seq,
                    ts=self._frame_ts or time.time(),
                    track_id=track_id,
                    alert_type=alert_type,
                    severity=severity,
                    zone_name=zone_name,
                    event_id=source_event_id,
                    flood=alert_type == "multiple_incidents",
                ),
                force=True,
            )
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
            alert_type=alert_type, severity=severity, event=source_event_id, track=track_id,
        )
        logger.info(
            "Alert: %s (%s) on camera %s, class=%s, conf=%.2f",
            alert_type,
            severity,
            self.camera_id,
            class_name,
            confidence,
        )

    def _on_clip_provenance(self, summary) -> None:
        """Emit operator trace receipt when a lossless SEI-chained GOP clip is sealed."""
        epoch_tag = summary.epoch_ids[-1] if summary.epoch_ids else 0
        score = self._last_gop_forensic_score
        score_text = f" · splice_p={score:.3f}" if score is not None else ""
        try:
            self.trace.emit(
                "alert",
                (
                    f"provenance: GOP lossless remux ({summary.gop_count} GOPs, SEI chained)"
                    f"{score_text} · epoch=#{epoch_tag} signed"
                ),
                gop_count=summary.gop_count,
                gop_merkle_root=summary.gop_merkle_root,
                epoch_id=epoch_tag,
            )
        except Exception:
            logger.debug("Could not emit GOP provenance trace receipt", exc_info=True)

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
            with self._pattern_clip_lock:
                is_pattern_clip = source_event_id in self._pattern_event_ids
                if is_pattern_clip:
                    self._pattern_event_ids.discard(source_event_id)
            if is_pattern_clip:
                if self.pattern_stage is not None and error is None and digest is not None:
                    self.pattern_stage.publish_clip(
                        self.camera_id,
                        source_event_id,
                        clip_path,
                        digest,
                        duration_s,
                    )
                continue
            prov_summary = self.recorder.get_clip_provenance(clip_path)
            clip_event: dict[str, object] = {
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
            if prov_summary is not None:
                clip_event["provenance"] = {
                    "remux_mode": prov_summary.remux_mode,
                    "gop_count": prov_summary.gop_count,
                    "gop_merkle_root": prov_summary.gop_merkle_root,
                    "sei_chain_head": prov_summary.sei_chain_head,
                    "sei_chain_valid": bool(prov_summary.gop_count > 0),
                    "epoch_id": prov_summary.epoch_ids[-1] if prov_summary.epoch_ids else 0,
                    "gop_forensic_score": self._last_gop_forensic_score,
                    "model_sha256": self._loaded_model_sha256,
                    "trt_hmac": self._loaded_trt_hmac,
                }
            payload = json.dumps(clip_event)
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
