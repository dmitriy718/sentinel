"""Deterministic frame-to-client event pipeline replay fixtures.

Provides zero-flakiness synthetic BGR frames, deterministic YOLO-compatible
detection results, an injectable monotonic clock, synchronous clip recording,
and reusable intrusion, flood-collapse, and cross-tenant tamper scenarios.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from sentinel.alert_engine import AlertEngine
from sentinel.config import SentinelConfig
from sentinel.inference.live import LiveDemand, LiveOutput, TransientPublisher
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.inference.trace import InferenceTrace
from sentinel.utils.transient_redis import live_demand_key

CLASS_NAMES: dict[int, str] = {
    0: "person",
    2: "car",
    43: "knife",
    80: "smoke",
    81: "fire",
}

CLASS_IDS: dict[str, int] = {name: cid for cid, name in CLASS_NAMES.items()}

_CLASS_BGR_COLORS: dict[str, tuple[int, int, int]] = {
    "person": (40, 200, 60),
    "car": (220, 140, 30),
    "knife": (30, 30, 230),
    "smoke": (160, 160, 160),
    "fire": (20, 120, 250),
}


class FakeClock:
    """Deterministic monotonic clock injectable into ``AlertEngine``."""

    def __init__(self, initial: float = 1000.0) -> None:
        self._now = float(initial)

    @property
    def now(self) -> float:
        return self._now

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("Monotonic clock cannot move backwards")
        self._now += float(seconds)
        return self._now

    def set(self, value: float) -> float:
        target = float(value)
        if target < self._now:
            raise ValueError("Monotonic clock cannot move backwards")
        self._now = target
        return self._now


@dataclass(frozen=True)
class ReplayDetection:
    """Single deterministic object detection in source-pixel coordinates."""

    class_name: str
    bbox: tuple[float, float, float, float]
    confidence: float = 0.92
    cls_id: int | None = None

    @property
    def resolved_cls_id(self) -> int:
        if self.cls_id is not None:
            return self.cls_id
        return CLASS_IDS.get(self.class_name, 0)


@dataclass(frozen=True)
class ReplayFrame:
    """Recorded synthetic camera frame with controllable timestamps and detections."""

    seq: int
    capture_ts: float
    monotonic_s: float
    detections: tuple[ReplayDetection, ...] = ()
    width: int = 640
    height: int = 480
    label: str = ""

    def render_bgr(self) -> np.ndarray:
        """Synthesize a deterministic uint8 BGR frame with detection boxes drawn."""
        frame = np.zeros((self.height, self.width, 3), dtype=np.uint8)
        # Subtle deterministic background pattern indexed by sequence number
        frame[:, :, 0] = (24 + (self.seq * 7)) % 180
        frame[:, :, 1] = (32 + (self.seq * 5)) % 180
        frame[:, :, 2] = (40 + (self.seq * 3)) % 180

        for det in self.detections:
            x1 = max(0, min(self.width - 1, int(round(det.bbox[0]))))
            y1 = max(0, min(self.height - 1, int(round(det.bbox[1]))))
            x2 = max(x1 + 1, min(self.width, int(round(det.bbox[2]))))
            y2 = max(y1 + 1, min(self.height, int(round(det.bbox[3]))))
            color = _CLASS_BGR_COLORS.get(det.class_name, (200, 200, 200))
            frame[y1:y2, x1:x2] = color
        return frame


class DeterministicBox:
    """Minimal Ultralytics-compatible detection box."""

    def __init__(self, det: ReplayDetection) -> None:
        self.cls = np.array([det.resolved_cls_id], dtype=np.int32)
        self.conf = np.array([det.confidence], dtype=np.float32)
        self.xyxy = np.array([list(det.bbox)], dtype=np.float32)


class DeterministicResult:
    """Minimal Ultralytics-compatible inference result object."""

    def __init__(
        self,
        detections: Sequence[ReplayDetection],
        names: dict[int, str] | None = None,
    ) -> None:
        self.boxes = [DeterministicBox(det) for det in detections]
        self.names = dict(names or CLASS_NAMES)


class DeterministicDetector:
    """Deterministic detector producing pre-recorded YOLO-shaped results per frame."""

    def __init__(
        self,
        frames: Sequence[ReplayFrame] = (),
        *,
        names: dict[int, str] | None = None,
    ) -> None:
        self.names = dict(names or CLASS_NAMES)
        self._by_seq: dict[int, tuple[ReplayDetection, ...]] = {
            frame.seq: frame.detections for frame in frames
        }
        self._sequence: list[ReplayFrame] = list(frames)
        self._cursor = 0

    def infer(self, frame: ReplayFrame) -> DeterministicResult:
        """Return the deterministic detection result for a ``ReplayFrame``."""
        return DeterministicResult(frame.detections, names=self.names)

    def __call__(
        self,
        _frame_bgr: np.ndarray,
        *,
        seq: int | None = None,
    ) -> list[DeterministicResult]:
        if seq is not None and seq in self._by_seq:
            return [DeterministicResult(self._by_seq[seq], names=self.names)]
        if self._cursor < len(self._sequence):
            recorded = self._sequence[self._cursor]
            self._cursor += 1
            return [DeterministicResult(recorded.detections, names=self.names)]
        return [DeterministicResult((), names=self.names)]


@dataclass(frozen=True)
class RecordedClipArtifact:
    """Metadata for a clip deterministically written during replay."""

    source_event_id: str
    clip_path: str
    thumbnail_path: str
    size_bytes: int
    sha256: str
    duration_s: float
    gop_merkle_root: str
    sei_chain_head: str


class DeterministicClipRecorder:
    """Synchronous, thread-free clip recorder for deterministic replay tests."""

    def __init__(self, clips_dir: str | Path, tenant_id: int, camera_id: int) -> None:
        self.clips_dir = Path(clips_dir)
        self.tenant_id = int(tenant_id)
        self.camera_id = int(camera_id)
        self.fed_frames = 0
        self.recorded: dict[str, RecordedClipArtifact] = {}

    def feed_frame(self, frame: np.ndarray) -> None:
        if frame is not None and frame.size > 0:
            self.fed_frames += 1

    def trigger_recording(
        self,
        frame: np.ndarray,
        source_event_id: str,
    ) -> tuple[str, str]:
        camera_dir = self.clips_dir / str(self.tenant_id) / str(self.camera_id)
        camera_dir.mkdir(parents=True, exist_ok=True)
        clip_path = (camera_dir / f"{source_event_id}.mp4").resolve()
        thumb_path = (camera_dir / f"{source_event_id}.jpg").resolve()

        # Deterministic synthetic MP4-like evidence bytes derived from frame & event ID
        frame_digest = hashlib.sha256(frame.tobytes()).digest()
        clip_bytes = (
            b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
            + source_event_id.encode("utf-8")
            + frame_digest
        )
        clip_path.write_bytes(clip_bytes)
        thumb_path.write_bytes(b"\xff\xd8\xff\xe0" + frame_digest[:16] + b"\xff\xd9")

        clip_sha256 = hashlib.sha256(clip_bytes).hexdigest()
        gop_merkle_root = hashlib.sha256(
            f"gop-merkle:{source_event_id}:{clip_sha256}".encode("utf-8")
        ).hexdigest()
        sei_chain_head = hashlib.sha256(
            f"sei-chain:{source_event_id}:{clip_sha256}".encode("utf-8")
        ).hexdigest()

        self.recorded[source_event_id] = RecordedClipArtifact(
            source_event_id=source_event_id,
            clip_path=str(clip_path),
            thumbnail_path=str(thumb_path),
            size_bytes=len(clip_bytes),
            sha256=clip_sha256,
            duration_s=4.0,
            gop_merkle_root=gop_merkle_root,
            sei_chain_head=sei_chain_head,
        )
        return str(clip_path), str(thumb_path)

    def build_finalized_event(
        self,
        source_event_id: str,
        *,
        include_provenance: bool = True,
    ) -> dict[str, Any]:
        artifact = self.recorded[source_event_id]
        event: dict[str, Any] = {
            "event_kind": "clip_finalized",
            "source_event_id": artifact.source_event_id,
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "clip_path": artifact.clip_path,
            "thumbnail_path": artifact.thumbnail_path,
            "duration_s": artifact.duration_s,
            "size_bytes": artifact.size_bytes,
            "sha256": artifact.sha256,
        }
        if include_provenance:
            event["provenance"] = {
                "remux_mode": "lossless_mp4_remux",
                "gop_count": 3,
                "gop_merkle_root": artifact.gop_merkle_root,
                "sei_chain_head": artifact.sei_chain_head,
                "sei_chain_valid": True,
                "epoch_id": 0,
                "gop_forensic_score": 0.04,
            }
        return event

    def shutdown(self, wait: bool = True) -> None:
        return None


@dataclass
class ReplayScenario:
    """Bundled deterministic scenario: zones, frames, detector, and fake clock."""

    name: str
    tenant_id: int
    camera_id: int
    zones: list[dict[str, Any]]
    frames: list[ReplayFrame]
    detector: DeterministicDetector
    clock: FakeClock
    flood_threshold: int = 5
    flood_window_s: float = 60.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CrossTenantTamperScenario:
    """Valid baseline alert plus three cross-tenant / path-tamper attack payloads."""

    valid_event: dict[str, Any]
    forged_camera_event: dict[str, Any]
    forged_zone_event: dict[str, Any]
    forged_clip_path_event: dict[str, Any]


def make_intrusion_replay_scenario(
    *,
    tenant_id: int = 1,
    camera_id: int = 1,
    zone_id: int = 10,
    width: int = 640,
    height: int = 480,
    start_ts: float = 1700000000.0,
    start_mono: float = 1000.0,
) -> ReplayScenario:
    """Build a deterministic person-entering-restricted-zone replay scenario.

    Frames 1-3: Person walks smoothly rightward outside the restricted zone
    (overlapping boxes maintain one continuous ByteTrack ID).
    Frame 4: Person crosses into the restricted zone -> fires 1st intrusion alert.
    Frame 5 (+60s): Person stays inside zone within the 300s high-severity dedup
    window -> suppressed.
    Frame 6 (+301s): Person remains inside zone after dedup window expires ->
    fires 2nd intrusion alert.
    """
    zones = [
        {
            "id": zone_id,
            "name": "Restricted Vault",
            "zone_type": "restricted",
            "polygon": [[0.50, 0.20], [0.95, 0.20], [0.95, 0.90], [0.50, 0.90]],
            "is_enabled": True,
        }
    ]
    frames = [
        ReplayFrame(
            seq=1,
            capture_ts=start_ts + 0.0,
            monotonic_s=start_mono + 0.0,
            width=width,
            height=height,
            label="approach_outside_1",
            detections=(
                ReplayDetection("person", (140.0, 140.0, 260.0, 360.0), confidence=0.93),
            ),
        ),
        ReplayFrame(
            seq=2,
            capture_ts=start_ts + 0.2,
            monotonic_s=start_mono + 0.2,
            width=width,
            height=height,
            label="approach_outside_2",
            detections=(
                ReplayDetection("person", (195.0, 140.0, 315.0, 360.0), confidence=0.94),
            ),
        ),
        ReplayFrame(
            seq=3,
            capture_ts=start_ts + 0.4,
            monotonic_s=start_mono + 0.4,
            width=width,
            height=height,
            label="approach_outside_3",
            detections=(
                ReplayDetection("person", (250.0, 140.0, 370.0, 360.0), confidence=0.95),
            ),
        ),
        ReplayFrame(
            seq=4,
            capture_ts=start_ts + 0.6,
            monotonic_s=start_mono + 0.6,
            width=width,
            height=height,
            label="zone_entry_first_alert",
            detections=(
                ReplayDetection("person", (305.0, 140.0, 425.0, 360.0), confidence=0.96),
            ),
        ),
        ReplayFrame(
            seq=5,
            capture_ts=start_ts + 60.6,
            monotonic_s=start_mono + 60.6,
            width=width,
            height=height,
            label="inside_zone_suppressed_by_dedup",
            detections=(
                ReplayDetection("person", (310.0, 140.0, 430.0, 360.0), confidence=0.95),
            ),
        ),
        ReplayFrame(
            seq=6,
            capture_ts=start_ts + 301.6,
            monotonic_s=start_mono + 301.6,
            width=width,
            height=height,
            label="inside_zone_post_dedup_second_alert",
            detections=(
                ReplayDetection("person", (310.0, 140.0, 430.0, 360.0), confidence=0.95),
            ),
        ),
    ]
    return ReplayScenario(
        name="intrusion_dedup_replay",
        tenant_id=tenant_id,
        camera_id=camera_id,
        zones=zones,
        frames=frames,
        detector=DeterministicDetector(frames),
        clock=FakeClock(start_mono),
        metadata={"zone_id": zone_id},
    )


def make_flood_collapse_scenario(
    *,
    tenant_id: int = 1,
    camera_id: int = 1,
    zone_ids: Sequence[int] = (101, 102, 103, 104, 105, 106),
    flood_threshold: int = 5,
    flood_window_s: float = 60.0,
    width: int = 640,
    height: int = 480,
    start_ts: float = 1700001000.0,
    start_mono: float = 2000.0,
) -> ReplayScenario:
    """Build a rapid multi-zone burst scenario proving flood collapse and recovery.

    Creates 6 non-overlapping restricted zones across a 3x2 grid.
    Frames 1-5 trigger alerts 1s apart across distinct zones (no dedup collision):
    alerts 1-4 emit ``intrusion``, alert 5 hits ``flood_threshold=5`` and
    collapses to ``multiple_incidents`` while keeping ``original_alert_type="intrusion"``.
    Frame 6 advances ``FakeClock`` past ``flood_window_s`` (+65s) into zone 6,
    proving flood state clears and normal ``intrusion`` classification resumes.
    """
    if len(zone_ids) < flood_threshold + 1:
        raise ValueError(
            f"Need at least {flood_threshold + 1} zone_ids for flood collapse + recovery"
        )

    # 3 columns x 2 rows of non-overlapping normalized polygons
    cells = [
        (0.02, 0.05, 0.30, 0.45),
        (0.35, 0.05, 0.63, 0.45),
        (0.68, 0.05, 0.96, 0.45),
        (0.02, 0.55, 0.30, 0.95),
        (0.35, 0.55, 0.63, 0.95),
        (0.68, 0.55, 0.96, 0.95),
    ]
    zones: list[dict[str, Any]] = []
    frames: list[ReplayFrame] = []
    for idx, (zid, (nx1, ny1, nx2, ny2)) in enumerate(zip(zone_ids[:6], cells)):
        zones.append(
            {
                "id": int(zid),
                "name": f"Burst Zone {idx + 1}",
                "zone_type": "restricted",
                "polygon": [[nx1, ny1], [nx2, ny1], [nx2, ny2], [nx1, ny2]],
                "is_enabled": True,
            }
        )
        cx = ((nx1 + nx2) / 2.0) * width
        cy = ((ny1 + ny2) / 2.0) * height
        box = (cx - 40.0, cy - 60.0, cx + 40.0, cy + 60.0)
        offset_s = float(idx) if idx < flood_threshold else float(flood_window_s + 10.0)
        frames.append(
            ReplayFrame(
                seq=idx + 1,
                capture_ts=start_ts + offset_s,
                monotonic_s=start_mono + offset_s,
                width=width,
                height=height,
                label=(
                    f"burst_zone_{idx + 1}"
                    if idx < flood_threshold
                    else "post_flood_recovery"
                ),
                detections=(ReplayDetection("person", box, confidence=0.91),),
            )
        )

    return ReplayScenario(
        name="flood_collapse_replay",
        tenant_id=tenant_id,
        camera_id=camera_id,
        zones=zones,
        frames=frames,
        detector=DeterministicDetector(frames),
        clock=FakeClock(start_mono),
        flood_threshold=flood_threshold,
        flood_window_s=flood_window_s,
        metadata={"zone_ids": [int(z) for z in zone_ids[:6]]},
    )


def make_cross_tenant_tamper_scenario(
    *,
    tenant_a_id: int,
    camera_a_id: int,
    zone_a_id: int,
    tenant_b_id: int,
    camera_b_id: int,
    zone_b_id: int,
    valid_clip_path: str | None = None,
    forged_clip_path: str | None = None,
    timestamp_iso: str | None = None,
) -> CrossTenantTamperScenario:
    """Build a valid Tenant A alert plus forged cross-tenant & path-traversal events."""
    ts = timestamp_iso or datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc).isoformat()
    valid_event: dict[str, Any] = {
        "source_event_id": "replay-valid-tenant-a-0001",
        "tenant_id": tenant_a_id,
        "camera_id": camera_a_id,
        "zone_id": zone_a_id,
        "alert_type": "intrusion",
        "original_alert_type": "intrusion",
        "severity": "high",
        "confidence": 0.96,
        "class_name": "person",
        "bbox": {"x1": 305.0, "y1": 140.0, "x2": 425.0, "y2": 360.0},
        "clip_path": valid_clip_path,
        "thumbnail_path": None,
        "timestamp": ts,
    }
    forged_camera_event = {
        **valid_event,
        "source_event_id": "replay-tamper-camera-0001",
        "tenant_id": tenant_b_id,
        "camera_id": camera_a_id,
        "zone_id": zone_a_id,
        "clip_path": None,
    }
    forged_zone_event = {
        **valid_event,
        "source_event_id": "replay-tamper-zone-00001",
        "tenant_id": tenant_a_id,
        "camera_id": camera_a_id,
        "zone_id": zone_b_id,
        "clip_path": None,
    }
    forged_clip_path_event = {
        **valid_event,
        "source_event_id": "replay-tamper-clip-00001",
        "tenant_id": tenant_a_id,
        "camera_id": camera_a_id,
        "zone_id": zone_a_id,
        "clip_path": forged_clip_path
        or f"/tmp/nonexistent/{tenant_b_id}/{camera_b_id}/escape.mp4",
    }
    return CrossTenantTamperScenario(
        valid_event=valid_event,
        forged_camera_event=forged_camera_event,
        forged_zone_event=forged_zone_event,
        forged_clip_path_event=forged_clip_path_event,
    )


def build_replay_pipeline(
    scenario: ReplayScenario,
    *,
    redis_client: Any,
    clips_dir: str | Path,
    logs_dir: str | Path,
    models_dir: str | Path | None = None,
    save_clips: bool = True,
    transient_client_factory: Any | None = None,
) -> tuple[DetectionPipeline, DeterministicClipRecorder]:
    """Wire a production ``DetectionPipeline`` for deterministic in-memory replay."""
    resolved_models_dir = (
        Path(models_dir) if models_dir is not None else Path(logs_dir).parent / "models"
    )
    config = SentinelConfig(
        storage={
            "clips_dir": str(clips_dir),
            "logs_dir": str(logs_dir),
            "models_dir": str(resolved_models_dir),
        },
        inference={
            "tracker": "bytetrack",
            "confidence_threshold": 0.5,
            "tracker_low_threshold": 0.1,
        },
    )
    pipeline = DetectionPipeline(
        camera_id=scenario.camera_id,
        tenant_id=scenario.tenant_id,
        source_uri="replay://deterministic",
        source_type="rtsp",
        config=config,
        zones=scenario.zones,
        save_clips=save_clips,
        detect_all=False,
    )
    pipeline.alert_engine = AlertEngine(
        flood_threshold=scenario.flood_threshold,
        flood_window_s=scenario.flood_window_s,
        clock=scenario.clock,
    )
    pipeline.redis_client = redis_client
    pipeline.trace = InferenceTrace(redis_client, scenario.camera_id)

    # Replace threaded ClipRecorder with synchronous deterministic recorder
    pipeline.recorder.shutdown(wait=True)
    recorder = DeterministicClipRecorder(
        clips_dir=clips_dir,
        tenant_id=scenario.tenant_id,
        camera_id=scenario.camera_id,
    )
    pipeline.recorder = recorder  # type: ignore[assignment]

    if transient_client_factory is not None:
        transient = transient_client_factory()
        transient.set(live_demand_key(scenario.camera_id, 0), b"1", ex=60)
        demand = LiveDemand(transient_client_factory)
        demand.register(scenario.camera_id)
        demand.poll_once()
        publisher = TransientPublisher(transient_client_factory, clock=scenario.clock)
        pipeline.live = LiveOutput(publisher, demand)

    return pipeline, recorder


def run_replay_scenario(
    pipeline: DetectionPipeline,
    scenario: ReplayScenario,
) -> list[dict[str, Any]]:
    """Feed all frames in ``scenario`` through ``pipeline.process_result`` deterministically."""
    summaries: list[dict[str, Any]] = []
    for frame in scenario.frames:
        scenario.clock.set(frame.monotonic_s)
        frame_bgr = frame.render_bgr()
        result = scenario.detector.infer(frame)
        pipeline.process_result(
            frame_bgr,
            result,
            infer_ms=8.5,
            device="REPLAY",
            seq=frame.seq,
            capture_ts=frame.capture_ts,
        )
        tracks = pipeline.tracker.current()
        summaries.append(
            {
                "seq": frame.seq,
                "label": frame.label,
                "monotonic_s": frame.monotonic_s,
                "track_ids": [t.track_id for t in tracks],
                "track_centroids": {t.track_id: t.centroid for t in tracks},
            }
        )
    return summaries
