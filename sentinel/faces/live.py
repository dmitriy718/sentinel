"""Live face stage in the inference loop: compliance gate + GPU face detection + quality.

This is the *crop producer* half of the face pipeline (spec section A): for each
camera whose compliance gate is open it looks for a face in the head region of
tracked people, runs YuNet on the GPU, and scores the face against the live
quality gate. Quality-passing faces of unresolved tracks are sent, encrypted, over
``redis-transient`` to the faces service, which does identity matching. This
stage never computes or stores identity templates. Every decision is written to the camera's
live model trace so operators can see exactly why a face was or was not used.

GPU only: if the CUDA session cannot be created the stage reports itself as not
running. It never falls back to the CPU.
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Sequence

from sentinel.compliance.gate import GateDecision
from sentinel.faces.model_manifest import PAD_MODEL
from sentinel.faces.pad import (
    PAD_TELEMETRY_TTL_SECONDS,
    MiniFASNetPAD,
    PADOutcome,
    PADResult,
    VALID_PAD_IR_POLICIES,
    VALID_PAD_POLICIES,
    extract_pad_crop,
    get_pad_operational_telemetry,
)

if TYPE_CHECKING:  # numpy is an inference-only dependency
    import numpy as np

logger = logging.getLogger(__name__)

FACE_STATUS_KEY = "sentinel:faces:live:status"
FACE_STATUS_TTL_SECONDS = 30
LIVE_FUNNEL_KEY_PREFIX = "sentinel:faces:funnel:"
LIVE_FUNNEL_TTL_SECONDS = 120
GATE_REMINDER_SECONDS = 60.0
NO_FACE_REPEAT_SECONDS = 8.0
QUALITY_LINE_REPEAT_SECONDS = 3.0
OVERLAP_IOU = 0.2
CROP_TRACK_INTERVAL_SECONDS = 0.5
CROPS_PER_CAMERA_PER_SECOND = 6
CROPS_STREAM = "sentinel:faces:crops"
CROPS_STREAM_MAXLEN = 256
THUMB_MAX_SIDE = 160
_PAD_POLICY_RANK: dict[str, int] = {"disabled": 0, "advisory": 1, "required": 2}
_PAD_IR_POLICY_RANK: dict[str, int] = {"allow_ir_exempt": 0, "abstain_block": 1}


def _strictest_pad_policy(floor: str, override: str | None) -> str:
    if override not in _PAD_POLICY_RANK:
        return floor
    return override if _PAD_POLICY_RANK[override] >= _PAD_POLICY_RANK[floor] else floor


def _strictest_pad_ir_policy(floor: str, override: str | None) -> str:
    if override not in _PAD_IR_POLICY_RANK:
        return floor
    return override if _PAD_IR_POLICY_RANK[override] >= _PAD_IR_POLICY_RANK[floor] else floor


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
    """Upper part of a person box (where a face can be), padded and clipped.

    A box cut off by the bottom of the frame is a close-up, so its face can sit
    lower in the box; the region then covers its upper 80%.
    """
    bw, bh = box.x2 - box.x1, box.y2 - box.y1
    if bw < 8 or bh < 8:
        return None
    if box.y2 >= height - 2:
        head_h = bh * 0.80
    else:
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
        transient=None,
        vram_ledger=None,
        gpu_bus=None,
        pad_gate=None,
        pad_policy: str = "required",
        pad_ir_policy: str = "abstain_block",
        pad_status: str | None = None,
        pad_unavailable_reason: str | None = None,
    ) -> None:
        if pad_policy not in VALID_PAD_POLICIES:
            raise ValueError(f"Unsupported pad_policy: {pad_policy!r}")
        if pad_ir_policy not in VALID_PAD_IR_POLICIES:
            raise ValueError(f"Unsupported pad_ir_policy: {pad_ir_policy!r}")
        self.detector = detector
        # redis-transient client for crops; None means crops are not sent.
        self._transient = transient
        self.vram_ledger = vram_ledger
        self.gpu_bus = gpu_bus
        self.pad_gate = pad_gate
        self.pad_policy = pad_policy
        self.pad_ir_policy = pad_ir_policy
        if pad_status is not None:
            self.pad_status = pad_status
        elif pad_policy == "disabled":
            self.pad_status = "disabled"
        elif pad_gate is None:
            self.pad_status = "unavailable"
        elif not bool(getattr(pad_gate, "healthy", False)):
            self.pad_status = "unhealthy"
        else:
            self.pad_status = "ready"
        if pad_unavailable_reason is not None:
            self.pad_unavailable_reason: str | None = pad_unavailable_reason
        elif self.pad_status == "unavailable":
            self.pad_unavailable_reason = "PAD model is not loaded or failed manifest verification"
        elif self.pad_status == "unhealthy":
            self.pad_unavailable_reason = (
                getattr(pad_gate, "last_health_error", None) or "PAD startup health check failed"
            )
        else:
            self.pad_unavailable_reason = None
        self._last_box: OrderedDict[tuple[int, int], PersonBox] = OrderedDict()
        self._last_crop: OrderedDict[tuple[int, int], float] = OrderedDict()
        self._camera_crops: dict[int, list[float]] = {}
        self.sent_crops = 0
        self.dropped_crops = 0
        self.unavailable_reason = unavailable_reason if detector is None else None
        self._interval = 1.0 / max(live_fps, 0.1)
        self._max_people = max(1, max_people)
        self._clock = clock
        self._gates: dict[int, GateDecision] = {}
        self._camera_overrides: dict[int, tuple[float | None, float | None, float | None]] = {}
        self._camera_tenants: dict[int, int] = {}
        self._camera_pad_overrides: dict[int, tuple[str | None, str | None]] = {}
        self._camera_ir_verified: dict[int, bool] = {}
        self._funnel: dict[int, dict[str, int]] = {}
        self._gate_announced: dict[int, tuple[float, str]] = {}
        self._last_run: dict[int, float] = {}
        self._no_face: OrderedDict[tuple[int, int | None], float] = OrderedDict()
        self._lock = threading.RLock()

    @classmethod
    def from_models_dir(
        cls,
        models_dir: str,
        *,
        live_fps: float,
        max_people: int,
        device_id: int = 0,
        transient=None,
        vram_ledger=None,
        gpu_bus=None,
        pad_policy: str = "required",
        pad_ir_policy: str = "abstain_block",
        pad_model_sha256: str | None = None,
        allow_unpinned_pad_dev: bool = False,
        pad_session_factory=None,
    ):
        """Build the GPU detector and health-checked PAD gate, or report why unavailable."""
        try:
            from sentinel.faces.engine import FaceDetector  # noqa: PLC0415
            from sentinel.faces.model_manifest import DETECTOR_MODEL, resolve_face_models  # noqa: PLC0415
            from sentinel.gpu_runtime.vram_ledger import get_default_vram_ledger  # noqa: PLC0415

            ledger = vram_ledger or get_default_vram_ledger()
            path = resolve_face_models(models_dir)[DETECTOR_MODEL]
            detector = FaceDetector(
                path,
                device_id=device_id,
                vram_ledger=ledger,
            )
            pad_gate = None
            pad_status = "disabled" if pad_policy == "disabled" else "unavailable"
            pad_reason: str | None = None
            if pad_policy != "disabled":
                try:
                    from sentinel.faces.pad import MiniFASNetPAD  # noqa: PLC0415

                    pad_gate = MiniFASNetPAD.from_models_dir(
                        models_dir,
                        device_id=device_id,
                        vram_ledger=ledger,
                        ir_policy=pad_ir_policy,
                        expected_sha256=pad_model_sha256,
                        allow_unpinned_dev=allow_unpinned_pad_dev,
                        session_factory=pad_session_factory,
                    )
                    pad_status = "ready"
                    pad_reason = None
                except Exception as pad_exc:
                    pad_gate = None
                    pad_reason = str(pad_exc).splitlines()[0][:240] or pad_exc.__class__.__name__
                    pad_status = (
                        "unhealthy"
                        if "health check" in pad_reason.lower()
                        else "unavailable"
                    )
                    logger.warning(
                        "Live face PAD gate %s (pad_policy=%s): %s",
                        pad_status,
                        pad_policy,
                        pad_reason,
                    )
            return cls(
                detector=detector,
                live_fps=live_fps,
                max_people=max_people,
                transient=transient,
                vram_ledger=ledger,
                gpu_bus=gpu_bus,
                pad_gate=pad_gate,
                pad_policy=pad_policy,
                pad_ir_policy=pad_ir_policy,
                pad_status=pad_status,
                pad_unavailable_reason=pad_reason,
            )
        except Exception as exc:  # missing models, no onnxruntime-gpu, no CUDA
            reason = str(exc).splitlines()[0][:240] or exc.__class__.__name__
            logger.warning("Live face stage not running: %s", reason)
            return cls(
                unavailable_reason=reason,
                live_fps=live_fps,
                max_people=max_people,
                transient=transient,
                vram_ledger=vram_ledger,
                gpu_bus=gpu_bus,
                pad_policy=pad_policy,
                pad_ir_policy=pad_ir_policy,
                pad_status="disabled" if pad_policy == "disabled" else "unavailable",
                pad_unavailable_reason=None if pad_policy == "disabled" else reason,
            )

    @property
    def available(self) -> bool:
        return self.detector is not None

    def _bump_funnel(self, camera_id: int, field: str, delta: int = 1) -> None:
        counts = self._funnel.setdefault(int(camera_id), {})
        counts[field] = counts.get(field, 0) + delta

    def _current_pad_state(self) -> tuple[str, bool, str | None]:
        """Return ``(pad_status, pad_degraded, pad_reason)`` truthfully."""
        if self.pad_policy == "disabled":
            return ("disabled", False, None)
        if self.pad_gate is None:
            status = self.pad_status if self.pad_status in {"unavailable", "unhealthy"} else "unavailable"
            reason = self.pad_unavailable_reason or "PAD model is unavailable"
            return (status, self.pad_policy == "required", reason)
        if not bool(getattr(self.pad_gate, "healthy", False)):
            reason = (
                getattr(self.pad_gate, "last_health_error", None)
                or self.pad_unavailable_reason
                or "PAD health check failed"
            )
            return ("unhealthy", self.pad_policy == "required", reason)
        return ("ready", False, None)

    def _pad_model_identity(self) -> tuple[str, str]:
        if self.pad_gate is not None:
            model_version = str(getattr(self.pad_gate, "model_version", "") or PAD_MODEL)
            model_sha256 = str(getattr(self.pad_gate, "model_sha256", "") or "")
            return (model_version, model_sha256)
        return (PAD_MODEL, "")

    def _invoke_pad(
        self,
        camera_id: int,
        aligned_bgr: np.ndarray,
        *,
        tenant_id: int | None = None,
        ir_policy: str,
        ir_mode_verified: bool = False,
    ) -> PADResult:
        """Invoke ``self.pad_gate.check_liveness`` with fail-closed error handling."""
        fn = self.pad_gate.check_liveness
        eff_tenant = int(tenant_id) if tenant_id is not None else self._camera_tenants.get(camera_id)
        kwargs: dict[str, object] = {}
        try:
            sig = inspect.signature(fn)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if has_var_kw or "tenant_id" in sig.parameters:
                kwargs["tenant_id"] = eff_tenant
            if has_var_kw or "ir_policy" in sig.parameters:
                kwargs["ir_policy"] = ir_policy
            if has_var_kw or "ir_mode_verified" in sig.parameters:
                kwargs["ir_mode_verified"] = bool(ir_mode_verified)
        except (TypeError, ValueError):
            pass
        try:
            result = fn(camera_id, aligned_bgr, **kwargs)
        except PermissionError:
            raise
        except Exception as exc:
            logger.warning("PAD check_liveness raised unexpectedly for camera %s: %s", camera_id, exc)
            model_version, model_sha256 = self._pad_model_identity()
            if eff_tenant is not None:
                get_pad_operational_telemetry().record(
                    eff_tenant,
                    "error_blocked",
                    model_version=model_version,
                    model_sha256=model_sha256,
                )
            return PADResult(
                is_live=False,
                liveness_score=0.0,
                spoof_prob=1.0,
                reason="pad_inference_error",
                status="error",
                is_ir_abstain=False,
                model_version=model_version,
                model_sha256=model_sha256,
            )
        if eff_tenant is not None and not isinstance(self.pad_gate, MiniFASNetPAD):
            if getattr(result, "is_ir_abstain", False) or getattr(result, "status", "") == "ir_abstain":
                outcome: PADOutcome = "ir_abstain"
            elif getattr(result, "status", "") == "error":
                outcome = "error_blocked"
            elif getattr(result, "is_live", False):
                outcome = "live_pass"
            else:
                outcome = "spoof_reject"
            model_version, model_sha256 = self._pad_model_identity()
            get_pad_operational_telemetry().record(
                eff_tenant,
                outcome,
                model_version=str(getattr(result, "model_version", "") or model_version),
                model_sha256=str(getattr(result, "model_sha256", "") or model_sha256),
            )
        return result

    def publish_status(self, redis_client) -> None:
        """Best-effort liveness, per-camera funnel, and per-tenant PAD telemetry flush to main Redis."""
        import json  # noqa: PLC0415

        with self._lock:
            pad_state, pad_degraded, pad_reason = self._current_pad_state()
            pad_model_version, pad_model_sha256 = self._pad_model_identity()
            payload = {
                "available": self.available,
                "reason": self.unavailable_reason,
                "model": "YuNet 2026may (face detection)" if self.available else None,
                "open_cameras": sorted(c for c, d in self._gates.items() if d.open),
                "crops_sent": self.sent_crops,
                "crops_dropped": self.dropped_crops,
                "pad_policy": self.pad_policy,
                "pad_ir_policy": self.pad_ir_policy,
                "pad_status": pad_state,
                "pad_degraded": pad_degraded,
                "pad_reason": pad_reason,
                "pad_model_version": pad_model_version,
                "pad_model_sha256": pad_model_sha256,
            }
            funnel_snapshot = {cam_id: dict(counts) for cam_id, counts in self._funnel.items() if counts}
            known_tenants = set(self._camera_tenants.values())
        try:
            redis_client.set(FACE_STATUS_KEY, json.dumps(payload), ex=FACE_STATUS_TTL_SECONDS)
        except Exception:
            logger.debug("Could not publish face stage status", exc_info=True)
        for cam_id, counts in funnel_snapshot.items():
            try:
                key = live_funnel_key(cam_id)
                redis_client.hset(key, mapping={k: str(v) for k, v in counts.items()})
                redis_client.expire(key, LIVE_FUNNEL_TTL_SECONDS)
            except Exception:
                logger.debug("Could not publish live face funnel for camera %s", cam_id, exc_info=True)
        telemetry = get_pad_operational_telemetry()
        tenant_targets = sorted(known_tenants | set(telemetry.tenant_ids()))
        if tenant_targets:
            telemetry.publish_all_to_redis(
                redis_client,
                tenant_ids=tenant_targets,
                ttl_seconds=PAD_TELEMETRY_TTL_SECONDS,
            )

    # ── gate ────────────────────────────────────────────────────────────

    def set_gate(
        self,
        camera_id: int,
        decision: GateDecision,
        trace,
        *,
        context=None,
        tenant_id: int | None = None,
        live_min_iod: float | None = None,
        live_max_yaw: float | None = None,
        live_min_score: float | None = None,
    ) -> None:
        with self._lock:
            self._gates[camera_id] = decision
            use_ctx_overrides = context is not None and bool(getattr(context, "auto_enroll", False))
            eff_score = (
                live_min_score
                if live_min_score is not None
                else (getattr(context, "auto_enroll_min_score", None) if use_ctx_overrides else None)
            )
            eff_iod = (
                live_min_iod
                if live_min_iod is not None
                else (getattr(context, "auto_enroll_min_iod", None) if use_ctx_overrides else None)
            )
            eff_yaw = (
                live_max_yaw
                if live_max_yaw is not None
                else (getattr(context, "auto_enroll_max_yaw", None) if use_ctx_overrides else None)
            )
            if eff_score is None and eff_iod is None and eff_yaw is None:
                self._camera_overrides.pop(camera_id, None)
            else:
                self._camera_overrides[camera_id] = (eff_score, eff_iod, eff_yaw)
            ctx_tenant = (
                tenant_id
                if tenant_id is not None
                else (getattr(context, "tenant_id", None) if context is not None else None)
            )
            if ctx_tenant is not None:
                self._camera_tenants[camera_id] = int(ctx_tenant)
            ctx_pad_policy = getattr(context, "pad_policy", None) if context is not None else None
            ctx_pad_ir = getattr(context, "pad_ir_policy", None) if context is not None else None
            if ctx_pad_policy in VALID_PAD_POLICIES or ctx_pad_ir in VALID_PAD_IR_POLICIES:
                self._camera_pad_overrides[camera_id] = (
                    _strictest_pad_policy(self.pad_policy, ctx_pad_policy)
                    if ctx_pad_policy in VALID_PAD_POLICIES
                    else None,
                    _strictest_pad_ir_policy(self.pad_ir_policy, ctx_pad_ir)
                    if ctx_pad_ir in VALID_PAD_IR_POLICIES
                    else None,
                )
            else:
                self._camera_pad_overrides.pop(camera_id, None)
            if context is not None and getattr(context, "ir_mode_verified", False) is True:
                self._camera_ir_verified[camera_id] = True
            else:
                self._camera_ir_verified.pop(camera_id, None)
            self._announce(camera_id, trace, force=False)

    def forget(self, camera_id: int) -> None:
        with self._lock:
            self._gates.pop(camera_id, None)
            self._camera_overrides.pop(camera_id, None)
            self._camera_tenants.pop(camera_id, None)
            self._camera_pad_overrides.pop(camera_id, None)
            self._camera_ir_verified.pop(camera_id, None)
            self._funnel.pop(camera_id, None)
            self._camera_crops.pop(camera_id, None)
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
            text = "face: compliance gate open: looking for faces on the GPU"
        now = self._clock()
        last = self._gate_announced.get(camera_id)
        if not force and last and last[1] == text and now - last[0] < GATE_REMINDER_SECONDS:
            return
        self._gate_announced[camera_id] = (now, text)
        trace.emit("face", text, gate=decision.reason_code, open=decision.open and self.available)

    # ── per frame ───────────────────────────────────────────────────────

    def process(
        self,
        camera_id: int,
        trace,
        frame: np.ndarray,
        people: Sequence[PersonBox],
        *,
        seq: int | None = None,
        capture_ts: float | None = None,
        tenant_id: int | None = None,
    ) -> None:
        with self._lock:
            return self._process_unlocked(
                camera_id,
                trace,
                frame,
                people,
                seq=seq,
                capture_ts=capture_ts,
                tenant_id=tenant_id,
            )

    def _process_unlocked(
        self,
        camera_id: int,
        trace,
        frame: np.ndarray,
        people: Sequence[PersonBox],
        *,
        seq: int | None = None,
        capture_ts: float | None = None,
        tenant_id: int | None = None,
    ) -> None:
        decision = self._gates.get(camera_id)
        if decision is None or not decision.open or not self.available:
            if people:
                self._announce(camera_id, trace, force=False)  # periodic reminder while people are seen
            return
        if not people:
            return
        if self.vram_ledger is not None:
            if not self.vram_ledger.is_p2_gate_open(camera_id):
                return
        now = self._clock()
        if now - self._last_run.get(camera_id, float("-inf")) < self._interval:
            return
        self._last_run[camera_id] = now
        self._bump_funnel(camera_id, "frames_evaluated")

        import numpy as np  # noqa: PLC0415

        from sentinel.faces.engine import align_face, assess_quality  # noqa: PLC0415

        ov_score, ov_iod, ov_yaw = self._camera_overrides.get(camera_id, (None, None, None))
        height, width = frame.shape[:2]
        ranked = sorted(people, key=lambda p: p.area, reverse=True)[: self._max_people]
        for person in ranked:
            self._bump_funnel(camera_id, "people_checked")
            who = f"track #{person.track_id}" if person.track_id is not None else "person"
            region = head_region(person, width, height)
            if region is None:
                self._bump_funnel(camera_id, "skip_small_head")
                continue
            overlapping = any(
                other is not person and box_iou(person, other) > OVERLAP_IOU for other in people
            )
            jumped = self._box_jumped(camera_id, person)
            if (
                person.track_id is not None
                and not overlapping
                and not jumped
                and self._is_resolved(camera_id, person.track_id)
            ):
                self._bump_funnel(camera_id, "skip_resolved")
                continue  # identity already known for this track; re-verified by the faces service
            x1, y1, x2, y2 = region
            crop = np.ascontiguousarray(frame[y1:y2, x1:x2])
            if self.gpu_bus is not None and hasattr(self.gpu_bus, "register_p2_scratch"):
                try:
                    self.gpu_bus.register_p2_scratch(camera_id, "live_face_crop_cpu", crop)
                except Exception:
                    pass
            if self.vram_ledger is not None:
                try:
                    self.vram_ledger.record_p2_kernel(camera_id, count=1)
                except Exception:
                    return
            started = time.perf_counter()
            try:
                faces = self.detector.detect(crop)
            except Exception as exc:
                self._bump_funnel(camera_id, "skip_detector_error")
                trace.emit_throttled("face-error", 30.0, "face", f"face: detector error: {exc}"[:300])
                continue
            finally:
                if self.vram_ledger is not None and self.gpu_bus is not None:
                    # Also ensure P2 CUDA staging buffer exists & will be cudaMemsetAsync-zeroed on gate close.
                    try:
                        self.gpu_bus._ensure_p2_buffers(camera_id)
                    except Exception:
                        pass
            ms = (time.perf_counter() - started) * 1000
            best, why = pick_face_for_person(faces, person, region, height)
            if best is None:
                if "ambiguous" in why:
                    self._bump_funnel(camera_id, "skip_ambiguous_face")
                elif "belongs to someone else" in why:
                    self._bump_funnel(camera_id, "skip_other_person_face")
                else:
                    self._bump_funnel(camera_id, "skip_no_face")
                key = (camera_id, person.track_id)
                if now - self._no_face.get(key, float("-inf")) >= NO_FACE_REPEAT_SECONDS:
                    self._no_face[key] = now
                    self._no_face.move_to_end(key)
                    while len(self._no_face) > 2048:
                        self._no_face.popitem(last=False)
                    trace.emit("face", f"face: {who}: {why} · {ms:.1f} ms GPU", track=person.track_id)
                continue
            self._bump_funnel(camera_id, "faces_detected")
            try:
                aligned = align_face(crop, best.landmarks)
            except ValueError:
                self._bump_funnel(camera_id, "skip_align_error")
                continue
            q = assess_quality(
                best,
                aligned,
                live_min_score=ov_score,
                live_min_iod=ov_iod,
                live_max_yaw=ov_yaw,
            )
            pad_ok = True
            if q.passed_live:
                self._bump_funnel(camera_id, "quality_passed")
                cam_pad_policy, cam_pad_ir = self._camera_pad_overrides.get(camera_id, (None, None))
                eff_pad_policy = _strictest_pad_policy(self.pad_policy, cam_pad_policy)
                eff_pad_ir_policy = _strictest_pad_ir_policy(self.pad_ir_policy, cam_pad_ir)
                ir_verified = self._camera_ir_verified.get(camera_id, False)
                pad_ready = (
                    self.pad_gate is not None
                    and bool(getattr(self.pad_gate, "healthy", False))
                )
                eff_tenant_id = (
                    int(tenant_id) if tenant_id is not None else self._camera_tenants.get(camera_id)
                )
                if eff_pad_policy == "required":
                    if not pad_ready:
                        pad_ok = False
                        self._bump_funnel(camera_id, "skip_pad_unavailable")
                        self._bump_funnel(camera_id, "skip_pad")
                        if eff_tenant_id is not None:
                            pad_model_version, pad_model_sha256 = self._pad_model_identity()
                            get_pad_operational_telemetry().record(
                                eff_tenant_id,
                                "unavailable_blocked",
                                model_version=pad_model_version,
                                model_sha256=pad_model_sha256,
                            )
                        pad_err = (
                            (
                                getattr(self.pad_gate, "last_health_error", None)
                                if self.pad_gate is not None
                                else None
                            )
                            or self.pad_unavailable_reason
                            or "pad_model_unavailable"
                        )
                        trace.emit_throttled(
                            f"face-pad-unavail:{camera_id}",
                            10.0,
                            "face",
                            f"face: {who}: PAD required but unavailable ({pad_err}); blocking match",
                            track=person.track_id,
                        )
                    else:
                        face_box = getattr(best, "box", None)
                        face_xyxy = (
                            (
                                x1 + float(face_box[0]),
                                y1 + float(face_box[1]),
                                x1 + float(face_box[0]) + float(face_box[2]),
                                y1 + float(face_box[1]) + float(face_box[3]),
                            )
                            if face_box is not None and len(face_box) >= 4
                            else None
                        )
                        pad_crop = extract_pad_crop(
                            frame,
                            face_xyxy,
                            scale=2.7,
                            fallback=aligned,
                        )
                        pad_res = self._invoke_pad(
                            camera_id,
                            pad_crop,
                            tenant_id=eff_tenant_id,
                            ir_policy=eff_pad_ir_policy,
                            ir_mode_verified=ir_verified,
                        )
                        if getattr(pad_res, "is_ir_abstain", False) and not pad_res.is_live:
                            pad_ok = False
                            self._bump_funnel(camera_id, "skip_pad_ir_abstain")
                            self._bump_funnel(camera_id, "skip_pad")
                            trace.emit_throttled(
                                f"face-pad:{camera_id}:{person.track_id}",
                                10.0,
                                "face",
                                f"face: {who}: {pad_res.reason}",
                                track=person.track_id,
                            )
                        elif not pad_res.is_live:
                            pad_ok = False
                            if getattr(pad_res, "status", "") == "error":
                                self._bump_funnel(camera_id, "skip_pad_error")
                            else:
                                self._bump_funnel(camera_id, "skip_pad_spoof")
                            self._bump_funnel(camera_id, "skip_pad")
                            trace.emit_throttled(
                                f"face-pad:{camera_id}:{person.track_id}",
                                10.0,
                                "face",
                                f"face: {who}: {pad_res.reason}",
                                track=person.track_id,
                            )
                        else:
                            self._bump_funnel(camera_id, "pad_passed")
                elif eff_pad_policy == "advisory":
                    if not pad_ready:
                        self._bump_funnel(camera_id, "pad_advisory_unavailable")
                    else:
                        face_box = getattr(best, "box", None)
                        face_xyxy = (
                            (
                                x1 + float(face_box[0]),
                                y1 + float(face_box[1]),
                                x1 + float(face_box[0]) + float(face_box[2]),
                                y1 + float(face_box[1]) + float(face_box[3]),
                            )
                            if face_box is not None and len(face_box) >= 4
                            else None
                        )
                        pad_crop = extract_pad_crop(
                            frame,
                            face_xyxy,
                            scale=2.7,
                            fallback=aligned,
                        )
                        pad_res = self._invoke_pad(
                            camera_id,
                            pad_crop,
                            tenant_id=eff_tenant_id,
                            ir_policy=eff_pad_ir_policy,
                            ir_mode_verified=ir_verified,
                        )
                        if getattr(pad_res, "is_ir_abstain", False) and not pad_res.is_live:
                            self._bump_funnel(camera_id, "pad_advisory_ir_abstain")
                        elif not pad_res.is_live:
                            if getattr(pad_res, "status", "") == "error":
                                self._bump_funnel(camera_id, "pad_advisory_error")
                            else:
                                self._bump_funnel(camera_id, "pad_advisory_spoof")
                            trace.emit_throttled(
                                f"face-pad-advisory:{camera_id}:{person.track_id}",
                                10.0,
                                "face",
                                f"face: {who}: PAD advisory flag ({pad_res.reason})",
                                track=person.track_id,
                            )
                        else:
                            self._bump_funnel(camera_id, "pad_advisory_live")
                # eff_pad_policy == "disabled": explicitly skip PAD.
            else:
                self._bump_funnel(camera_id, "quality_failed")
                for reason in q.reasons:
                    if reason.startswith("live:"):
                        token = reason.split(":", 1)[1].split("<", 1)[0].split(">", 1)[0]
                        if token:
                            self._bump_funnel(camera_id, f"skip_live_{token}")
            sent = False
            if pad_ok and q.passed_live:
                if person.track_id is None:
                    self._bump_funnel(camera_id, "skip_no_track")
                elif self._transient is None:
                    self._bump_funnel(camera_id, "skip_no_transport")
                elif self._crop_allowed(camera_id, person.track_id, now):
                    sent = self._send_crop(
                        camera_id, person, region, best, aligned, crop, q,
                        overlapping=overlapping, jumped=jumped, seq=seq, capture_ts=capture_ts,
                    )
                    self._bump_funnel(camera_id, "crops_sent" if sent else "crops_dropped")
                else:
                    self._bump_funnel(camera_id, "skip_rate_limited")
            if q.passed_live:
                verdict = (
                    "passes the live quality gate → sent for identity matching"
                    if sent
                    else "passes the live quality gate"
                )
            else:
                live_reasons = [r.split(":", 1)[1] for r in q.reasons if r.startswith("live:")]
                verdict = "fails the live quality gate (" + ", ".join(live_reasons) + ")"
            trace.emit_throttled(
                f"face-q:{camera_id}:{person.track_id}:{q.passed_live}:{sent}",
                QUALITY_LINE_REPEAT_SECONDS,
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

    # ── crop transport ──────────────────────────────────────────────────

    def _box_jumped(self, camera_id: int, person: PersonBox) -> bool:
        if person.track_id is None:
            return False
        key = (camera_id, person.track_id)
        previous = self._last_box.get(key)
        self._last_box[key] = person
        self._last_box.move_to_end(key)
        while len(self._last_box) > 4096:
            self._last_box.popitem(last=False)
        if previous is None:
            return False
        pw = max(previous.x2 - previous.x1, 1.0)
        ph = max(previous.y2 - previous.y1, 1.0)
        dx = abs((person.x1 + person.x2) - (previous.x1 + previous.x2)) / 2
        dy = abs((person.y1 + person.y2) - (previous.y1 + previous.y2)) / 2
        size = (person.x2 - person.x1) * (person.y2 - person.y1) / (pw * ph)
        return dx > 0.5 * pw or dy > 0.5 * ph or not (0.6 <= size <= 1.67)

    def _is_resolved(self, camera_id: int, track_id: int) -> bool:
        if self._transient is None:
            return False
        try:
            return bool(self._transient.exists(resolved_key(camera_id, track_id)))
        except Exception:
            return False

    def _crop_allowed(self, camera_id: int, track_id: int, now: float) -> bool:
        if self._transient is None:
            return False
        key = (camera_id, track_id)
        if now - self._last_crop.get(key, float("-inf")) < CROP_TRACK_INTERVAL_SECONDS:
            return False
        window = [t for t in self._camera_crops.get(camera_id, []) if now - t < 1.0]
        if len(window) >= CROPS_PER_CAMERA_PER_SECOND:
            self._camera_crops[camera_id] = window
            self.dropped_crops += 1
            return False
        window.append(now)
        self._camera_crops[camera_id] = window
        self._last_crop[key] = now
        self._last_crop.move_to_end(key)
        while len(self._last_crop) > 4096:
            self._last_crop.popitem(last=False)
        return True

    def _send_crop(
        self, camera_id, person, region, face, aligned, crop, q, *, overlapping, jumped,
        seq=None, capture_ts=None,
    ) -> bool:
        """Encrypt the aligned face + a small head thumbnail and queue them for matching."""
        import base64  # noqa: PLC0415
        import json  # noqa: PLC0415

        import cv2  # noqa: PLC0415

        from sentinel.faces.messages import new_msg_id, seal_crop  # noqa: PLC0415

        ok_a, aligned_jpg = cv2.imencode(".jpg", aligned, [cv2.IMWRITE_JPEG_QUALITY, 92])
        thumb = crop
        h, w = thumb.shape[:2]
        if max(h, w) > THUMB_MAX_SIDE:
            scale = THUMB_MAX_SIDE / max(h, w)
            thumb = cv2.resize(thumb, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        ok_t, thumb_jpg = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not (ok_a and ok_t):
            return False
        rx1, ry1, _rx2, _ry2 = region
        fx, fy, fw, fh = face.box
        pw = max(person.x2 - person.x1, 1.0)
        ph = max(person.y2 - person.y1, 1.0)
        payload = {
            "aligned": base64.b64encode(aligned_jpg.tobytes()).decode("ascii"),
            "thumb": base64.b64encode(thumb_jpg.tobytes()).decode("ascii"),
            "quality": {
                "score": round(q.score, 4), "iod_px": round(q.iod_px, 2), "sharpness": round(q.sharpness, 2),
                "yaw": round(q.yaw_deg, 2), "roll": round(q.roll_deg, 2), "pitch": round(q.pitch_proxy, 3),
                "passed_enrollment": q.passed_enrollment,
            },
            "person_box": [round(person.x1, 1), round(person.y1, 1), round(person.x2, 1), round(person.y2, 1)],
            # Face box relative to the person box (fractions), so overlays move it with the track.
            "fb": [
                round((rx1 + fx - person.x1) / pw, 4), round((ry1 + fy - person.y1) / ph, 4),
                round(fw / pw, 4), round(fh / ph, 4),
            ],
            "overlapping": overlapping,
            "box_jump": jumped,
            # The video frame this face came from, so overlays align exactly.
            "seq": seq,
        }
        capture_ts = float(capture_ts) if capture_ts is not None else time.time()
        msg_id = new_msg_id()
        blob = seal_crop(camera_id, person.track_id, capture_ts, msg_id, json.dumps(payload).encode())
        try:
            self._transient.xadd(
                CROPS_STREAM,
                {
                    "msg_id": msg_id,
                    "camera_id": str(camera_id),
                    "track": str(person.track_id),
                    "ts": f"{capture_ts:.6f}",
                    "blob": blob,
                },
                maxlen=CROPS_STREAM_MAXLEN,
                approximate=True,
            )
        except Exception:
            self.dropped_crops += 1
            return False
        self.sent_crops += 1
        return True


def box_iou(a: PersonBox, b: PersonBox) -> float:
    ix = max(0.0, min(a.x2, b.x2) - max(a.x1, b.x1))
    iy = max(0.0, min(a.y2, b.y2) - max(a.y1, b.y1))
    inter = ix * iy
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def pick_face_for_person(
    faces, person: PersonBox, region, frame_height: int | None = None
) -> tuple[object | None, str]:
    """Attribute a detected face to this person, or explain why none is used.

    The face centre must lie inside the person box horizontally and in its
    upper part: the top 44% for a standing full-body box, the top 58% for a
    seated/wide-aspect box (width/height >= 0.55), or the top 80% when the box
    is cut off by the bottom of the frame (a close-up of head and shoulders).
    The candidate closest to the expected head point wins. If two candidates
    score within 0.1 of each other the crop is ambiguous and skipped.
    """
    if not faces:
        return None, "no face visible in the head region (turned away, covered, or too small)"
    rx1, ry1, _rx2, _ry2 = region
    ph = person.y2 - person.y1
    truncated = frame_height is not None and person.y2 >= frame_height - 2
    seated = (person.x2 - person.x1) / max(ph, 1.0) >= 0.55
    upper = 0.80 if truncated else (0.58 if seated else 0.44)
    head_x = (person.x1 + person.x2) / 2
    head_y = person.y1 + ((0.35 if truncated else (0.22 if seated else 0.12)) * ph)
    candidates = []
    for face in faces:
        fx, fy, fw, fh = face.box
        cx, cy = rx1 + fx + fw / 2, ry1 + fy + fh / 2
        if person.x1 <= cx <= person.x2 and person.y1 - 0.05 * ph <= cy <= person.y1 + upper * ph:
            candidates.append((face, (cx - head_x) ** 2 + (cy - head_y) ** 2))
    if not candidates:
        return None, "a face was found but it belongs to someone else"
    if len(candidates) > 1:
        scores = sorted((f.score for f, _ in candidates), reverse=True)
        if scores[0] - scores[1] < 0.1:
            return None, "two faces in this person's head region; skipped as ambiguous"
    return min(candidates, key=lambda item: item[1])[0], ""


def resolved_key(camera_id: int, track_id: int) -> str:
    return f"sentinel:faces:resolved:{int(camera_id)}:{int(track_id)}"


def live_funnel_key(camera_id: int) -> str:
    return f"{LIVE_FUNNEL_KEY_PREFIX}{int(camera_id)}"
