"""Live face stage in the inference loop: compliance gate + GPU face detection + quality.

This is the *crop producer* half of the face pipeline (spec section A): for each
camera whose compliance gate is open it looks for a face in the head region of
tracked people, runs YuNet on the GPU, and scores the face against the live
quality gate. It never computes, stores, or transmits identity templates; identity
matching belongs to the faces service. Every decision is written to the camera's
live model trace so operators can see exactly why a face was or was not used.

GPU only: if the CUDA session cannot be created the stage reports itself as not
running. It never falls back to the CPU.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Sequence

from sentinel.compliance.gate import GateDecision

if TYPE_CHECKING:  # numpy is an inference-only dependency
    import numpy as np

logger = logging.getLogger(__name__)

FACE_STATUS_KEY = "sentinel:faces:live:status"
FACE_STATUS_TTL_SECONDS = 30
GATE_REMINDER_SECONDS = 60.0
NO_FACE_REPEAT_SECONDS = 8.0


@dataclass(frozen=True)
class PersonBox:
    track_id: int | None
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


def head_region(box: PersonBox, width: int, height: int) -> tuple[int, int, int, int] | None:
    """Upper part of a person box (where a face can be), padded and clipped."""
    bw, bh = box.x2 - box.x1, box.y2 - box.y1
    if bw < 8 or bh < 8:
        return None
    head_h = min(bh, max(bw * 1.1, bh * 0.42))
    pad_x = bw * 0.10
    x1 = int(max(0, box.x1 - pad_x))
    x2 = int(min(width, box.x2 + pad_x))
    y1 = int(max(0, box.y1 - head_h * 0.10))
    y2 = int(min(height, box.y1 + head_h))
    if x2 - x1 < 8 or y2 - y1 < 8:
        return None
    return x1, y1, x2, y2


class LiveFaceStage:
    """Shared by all cameras in one inference process (one GPU session)."""

    def __init__(
        self,
        *,
        detector=None,
        unavailable_reason: str | None = None,
        live_fps: float = 2.0,
        max_people: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.detector = detector
        self.unavailable_reason = unavailable_reason if detector is None else None
        self._interval = 1.0 / max(live_fps, 0.1)
        self._max_people = max(1, max_people)
        self._clock = clock
        self._gates: dict[int, GateDecision] = {}
        self._gate_announced: dict[int, tuple[float, str]] = {}
        self._last_run: dict[int, float] = {}
        self._no_face: dict[tuple[int, int | None], float] = {}

    @classmethod
    def from_models_dir(cls, models_dir: str, *, live_fps: float, max_people: int, device_id: int = 0):
        """Build the GPU detector, or a stage that explains why it is not running."""
        try:
            from sentinel.faces.engine import FaceDetector, create_cuda_session  # noqa: PLC0415
            from sentinel.faces.model_manifest import DETECTOR_MODEL, resolve_face_models  # noqa: PLC0415

            path = resolve_face_models(models_dir)[DETECTOR_MODEL]
            detector = FaceDetector(
                path, session_factory=lambda p: create_cuda_session(p, device_id=device_id)
            )
            return cls(detector=detector, live_fps=live_fps, max_people=max_people)
        except Exception as exc:  # missing models, no onnxruntime-gpu, no CUDA
            reason = str(exc).splitlines()[0][:240] or exc.__class__.__name__
            logger.warning("Live face stage not running: %s", reason)
            return cls(unavailable_reason=reason, live_fps=live_fps, max_people=max_people)

    @property
    def available(self) -> bool:
        return self.detector is not None

    def publish_status(self, redis_client) -> None:
        """Best-effort liveness for the trace API and readiness (expires if inference dies)."""
        import json  # noqa: PLC0415

        payload = {
            "available": self.available,
            "reason": self.unavailable_reason,
            "model": "YuNet 2026may (face detection)" if self.available else None,
            "open_cameras": sorted(c for c, d in self._gates.items() if d.open),
        }
        try:
            redis_client.set(FACE_STATUS_KEY, json.dumps(payload), ex=FACE_STATUS_TTL_SECONDS)
        except Exception:
            logger.debug("Could not publish face stage status", exc_info=True)

    # ── gate ────────────────────────────────────────────────────────────

    def set_gate(self, camera_id: int, decision: GateDecision, trace) -> None:
        self._gates[camera_id] = decision
        self._announce(camera_id, trace, force=False)

    def forget(self, camera_id: int) -> None:
        self._gates.pop(camera_id, None)
        self._gate_announced.pop(camera_id, None)
        self._last_run.pop(camera_id, None)

    def _announce(self, camera_id: int, trace, *, force: bool) -> None:
        decision = self._gates.get(camera_id)
        if decision is None:
            return
        if not decision.open:
            text = f"face: {decision.reason_text}"
            if decision.unlock_hint:
                text += f" · next step: {decision.unlock_hint}"
        elif not self.available:
            text = f"face: gate open, but face detection is not running on this device: {self.unavailable_reason}"
        else:
            text = (
                "face: compliance gate open: looking for faces on the GPU "
                "(identity matching runs in the faces service)"
            )
        now = self._clock()
        last = self._gate_announced.get(camera_id)
        if not force and last and last[1] == text and now - last[0] < GATE_REMINDER_SECONDS:
            return
        self._gate_announced[camera_id] = (now, text)
        trace.emit("face", text, gate=decision.reason_code, open=decision.open and self.available)

    # ── per frame ───────────────────────────────────────────────────────

    def process(self, camera_id: int, trace, frame: np.ndarray, people: Sequence[PersonBox]) -> None:
        decision = self._gates.get(camera_id)
        if decision is None or not decision.open or not self.available:
            if people:
                self._announce(camera_id, trace, force=False)  # periodic reminder while people are seen
            return
        if not people:
            return
        now = self._clock()
        if now - self._last_run.get(camera_id, float("-inf")) < self._interval:
            return
        self._last_run[camera_id] = now

        import numpy as np  # noqa: PLC0415

        from sentinel.faces.engine import align_face, assess_quality  # noqa: PLC0415

        height, width = frame.shape[:2]
        for person in sorted(people, key=lambda p: p.area, reverse=True)[: self._max_people]:
            who = f"track #{person.track_id}" if person.track_id is not None else "person"
            region = head_region(person, width, height)
            if region is None:
                continue
            x1, y1, x2, y2 = region
            crop = np.ascontiguousarray(frame[y1:y2, x1:x2])
            started = time.perf_counter()
            try:
                faces = self.detector.detect(crop)
            except Exception as exc:
                trace.emit_throttled("face-error", 30.0, "face", f"face: detector error: {exc}"[:300])
                continue
            ms = (time.perf_counter() - started) * 1000
            if not faces:
                key = (camera_id, person.track_id)
                if now - self._no_face.get(key, float("-inf")) >= NO_FACE_REPEAT_SECONDS:
                    self._no_face[key] = now
                    if len(self._no_face) > 2048:
                        self._no_face.clear()
                    trace.emit(
                        "face",
                        f"face: {who}: no face visible in the head region "
                        f"(turned away, covered, or too small) · {ms:.1f} ms GPU",
                        track=person.track_id,
                    )
                continue
            best = max(faces, key=lambda f: f.score)
            try:
                aligned = align_face(crop, best.landmarks)
            except ValueError:
                continue
            q = assess_quality(best, aligned)
            if q.passed_live:
                verdict = "passes the live quality gate → eligible for identity matching"
            else:
                live_reasons = [r.split(":", 1)[1] for r in q.reasons if r.startswith("live:")]
                verdict = "fails the live quality gate (" + ", ".join(live_reasons) + ")"
            trace.emit(
                "face",
                f"face: {who}: face {q.score:.2f} · eye distance {q.iod_px:.0f} px · "
                f"yaw {q.yaw_deg:+.0f}° · sharpness {q.sharpness:.0f} · {verdict} · {ms:.1f} ms GPU",
                track=person.track_id,
                score=round(q.score, 3),
                iod_px=round(q.iod_px, 1),
                yaw=round(q.yaw_deg, 1),
                sharpness=round(q.sharpness, 1),
                passed_live=q.passed_live,
            )
