"""MiniFASNet-V2 face Presentation Attack Detection (PAD) gate on P2 (F4.11).

Separates:
- **Unlabeled operational PAD telemetry** (:class:`PADOperationalTelemetry`):
  per-tenant live operational counts (`attempts`, `live_pass`, `spoof_reject`,
  `ir_abstain`, `error_blocked`, `unavailable_blocked`) tagged with
  ``model_version`` and ``model_sha256``, explicitly marked
  ``not_certification_evidence=True`` and never presented as ISO/IEC 30107-3
  APCER/BPCER.
- **Labeled benchmark evaluation** (:func:`evaluate_labeled_pad_dataset`):
  ISO/IEC 30107-3 APCER (worst-case PAI species), overall attack acceptance
  rate, BPCER, ACER, per-species breakdown, and exact 95% Wilson score
  confidence intervals (:func:`wilson_ci`) computed strictly on ground-truth
  labeled datasets.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # sentinel-core (API/worker) container omits OpenCV
    cv2 = None  # type: ignore[assignment]
import numpy as np

from sentinel.faces.model_manifest import (
    PAD_MODEL,
    PAD_MODELS,
    PAD_OUTPUT_CONVENTION,
    sha256_file,
    verify_pad_model,
)
from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2, VRAMLedger
from sentinel.inference.ort_cuda import create_cuda_session, ensure_gpu_session
from sentinel.metrics.exporter import global_metrics_registry

logger = logging.getLogger(__name__)

_SCRATCH_NAME = "p2_minifasnet_80"
_INPUT_H = 80
_INPUT_W = 80

PADStatus = Literal["live", "spoof", "ir_abstain", "error"]
PADIRPolicy = Literal["abstain_block", "allow_ir_exempt"]
PADOutcome = Literal[
    "live_pass",
    "spoof_reject",
    "ir_abstain",
    "error_blocked",
    "unavailable_blocked",
]
PADSampleLabel = Literal["bona_fide", "attack"]

VALID_PAD_POLICIES: frozenset[str] = frozenset({"required", "advisory", "disabled"})
VALID_PAD_IR_POLICIES: frozenset[str] = frozenset({"abstain_block", "allow_ir_exempt"})
VALID_PAD_OUTCOMES: frozenset[str] = frozenset(
    {"live_pass", "spoof_reject", "ir_abstain", "error_blocked", "unavailable_blocked"}
)
VALID_PAD_STATUSES: frozenset[str] = frozenset({"live", "spoof", "ir_abstain", "error"})
VALID_PAD_LABELS: frozenset[str] = frozenset({"bona_fide", "attack"})

PAD_TELEMETRY_KEY_PREFIX = "sentinel:faces:pad:telemetry:"
PAD_TELEMETRY_TTL_SECONDS = 300
_OPERATIONAL_TELEMETRY_NOTE = (
    "Unlabeled operational PAD counters only. Ground-truth bona-fide/attack labels "
    "are absent in live traffic; do not interpret as ISO/IEC 30107-3 APCER/BPCER "
    "or certification evidence."
)


def pad_telemetry_key(tenant_id: int) -> str:
    """Return the main-Redis key storing a tenant's operational PAD telemetry."""
    return f"{PAD_TELEMETRY_KEY_PREFIX}{int(tenant_id)}"


def wilson_ci(
    successes: int,
    total: int,
    z: float = 1.959963984540054,
) -> tuple[float, float]:
    """Compute the exact Wilson score confidence interval for a binomial proportion.

    Returns ``(0.0, 1.0)`` when ``total == 0``.
    """
    n = int(total)
    k = int(successes)
    if n < 0:
        raise ValueError(f"total must be >= 0, got {n}")
    if k < 0 or k > n:
        raise ValueError(f"successes must be in [0, {n}], got {k}")
    zf = float(z)
    if not math.isfinite(zf) or zf < 0.0:
        raise ValueError(f"z must be finite and >= 0, got {z!r}")
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    z2 = zf * zf
    denom = 1.0 + (z2 / n)
    center = (p + (z2 / (2.0 * n))) / denom
    margin = (zf * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))) / denom
    low = max(0.0, center - margin)
    high = min(1.0, center + margin)
    return (float(low), float(high))


class PADOperationalTelemetry:
    """Thread-safe, per-tenant unlabeled operational PAD counter store.

    Strictly separated from labeled ISO/IEC 30107-3 evaluation: never computes
    or emits APCER, BPCER, or ACER on unlabeled operational traffic.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tenants: dict[int, dict[str, Any]] = {}

    @staticmethod
    def _empty_bucket(model_version: str = PAD_MODEL, model_sha256: str = "") -> dict[str, Any]:
        return {
            "attempts": 0,
            "live_pass": 0,
            "spoof_reject": 0,
            "ir_abstain": 0,
            "error_blocked": 0,
            "unavailable_blocked": 0,
            "model_version": str(model_version or PAD_MODEL),
            "model_sha256": str(model_sha256 or ""),
            "last_updated_at": None,
        }

    def record(
        self,
        tenant_id: int | None,
        outcome: PADOutcome,
        *,
        model_version: str = PAD_MODEL,
        model_sha256: str = "",
        count: int = 1,
    ) -> None:
        """Record an unlabeled operational PAD outcome for *tenant_id*.

        Also updates Prometheus ``sentinel_pad_attempts_total{tenant_id, outcome}``.
        Calls with ``tenant_id=None`` are ignored so unattributed/benchmark traffic
        cannot pollute any tenant's operational counters.
        """
        if outcome not in VALID_PAD_OUTCOMES:
            raise ValueError(f"Unsupported PAD operational outcome: {outcome!r}")
        if tenant_id is None:
            return
        tid = int(tenant_id)
        delta = int(count)
        if delta <= 0:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            bucket = self._tenants.get(tid)
            if bucket is None:
                bucket = self._empty_bucket(model_version=model_version, model_sha256=model_sha256)
                self._tenants[tid] = bucket
            bucket["attempts"] += delta
            bucket[outcome] += delta
            if model_version:
                bucket["model_version"] = str(model_version)
            if model_sha256:
                bucket["model_sha256"] = str(model_sha256)
            bucket["last_updated_at"] = now_iso
        global_metrics_registry.record_pad_attempt(tid, outcome, count=float(delta))

    def snapshot_for_tenant(self, tenant_id: int) -> dict[str, Any]:
        """Return a strictly unlabeled operational telemetry snapshot for *tenant_id*."""
        tid = int(tenant_id)
        with self._lock:
            bucket = self._tenants.get(tid)
            if bucket is None:
                bucket = self._empty_bucket()
            else:
                bucket = dict(bucket)
        return {
            "tenant_id": tid,
            "telemetry_kind": "operational_unlabeled",
            "not_certification_evidence": True,
            "note": _OPERATIONAL_TELEMETRY_NOTE,
            "model_version": str(bucket["model_version"]),
            "model_sha256": str(bucket["model_sha256"]),
            "attempts": int(bucket["attempts"]),
            "live_pass": int(bucket["live_pass"]),
            "spoof_reject": int(bucket["spoof_reject"]),
            "ir_abstain": int(bucket["ir_abstain"]),
            "error_blocked": int(bucket["error_blocked"]),
            "unavailable_blocked": int(bucket["unavailable_blocked"]),
            "last_updated_at": bucket["last_updated_at"],
        }

    def tenant_ids(self) -> list[int]:
        """Return sorted tenant IDs that have operational PAD telemetry recorded."""
        with self._lock:
            return sorted(self._tenants.keys())

    def publish_tenant_snapshot(
        self,
        redis_client: Any,
        tenant_id: int,
        *,
        ttl_seconds: int = PAD_TELEMETRY_TTL_SECONDS,
    ) -> bool:
        """Publish a zero-PII operational telemetry snapshot for *tenant_id* to Redis."""
        if redis_client is None:
            return False
        payload = self.snapshot_for_tenant(tenant_id)
        try:
            redis_client.set(
                pad_telemetry_key(tenant_id),
                json.dumps(payload),
                ex=max(1, int(ttl_seconds)),
            )
            return True
        except Exception:
            logger.debug(
                "Could not publish PAD operational telemetry for tenant %s",
                tenant_id,
                exc_info=True,
            )
            return False

    def publish_all_to_redis(
        self,
        redis_client: Any,
        *,
        tenant_ids: Sequence[int] | None = None,
        ttl_seconds: int = PAD_TELEMETRY_TTL_SECONDS,
    ) -> int:
        """Publish per-tenant operational telemetry snapshots to Redis (zero PII)."""
        if redis_client is None:
            return 0
        targets = (
            sorted({int(t) for t in tenant_ids})
            if tenant_ids is not None
            else self.tenant_ids()
        )
        published = 0
        for tid in targets:
            if self.publish_tenant_snapshot(redis_client, tid, ttl_seconds=ttl_seconds):
                published += 1
        return published

    def reset(self) -> None:
        """Clear all in-memory operational counters (intended for tests)."""
        with self._lock:
            self._tenants.clear()


_pad_operational_telemetry = PADOperationalTelemetry()


def get_pad_operational_telemetry() -> PADOperationalTelemetry:
    """Return the process-wide :class:`PADOperationalTelemetry` singleton."""
    return _pad_operational_telemetry


def reset_pad_operational_telemetry() -> PADOperationalTelemetry:
    """Reset and return the process-wide :class:`PADOperationalTelemetry` singleton."""
    _pad_operational_telemetry.reset()
    return _pad_operational_telemetry


def parse_pad_telemetry_snapshot(
    raw: bytes | str | dict[str, Any] | None,
    *,
    expected_tenant_id: int,
) -> dict[str, Any] | None:
    """Parse and sanitize a Redis operational PAD telemetry snapshot for *expected_tenant_id*.

    Enforces tenant match, strips any non-operational keys (never allowing
    APCER/BPCER/ACER to leak into operational telemetry), and preserves
    ``not_certification_evidence=True``.
    """
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
    elif isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
    elif isinstance(raw, dict):
        data = raw
    else:
        return None
    if not isinstance(data, dict):
        return None
    tid = int(expected_tenant_id)
    raw_tid = data.get("tenant_id")
    if raw_tid is not None:
        try:
            if int(raw_tid) != tid:
                return None
        except (TypeError, ValueError):
            return None

    def _safe_nonneg_int(val: Any) -> int:
        try:
            return max(0, int(val))
        except (TypeError, ValueError):
            return 0

    live_pass = _safe_nonneg_int(data.get("live_pass", 0))
    spoof_reject = _safe_nonneg_int(data.get("spoof_reject", 0))
    ir_abstain = _safe_nonneg_int(data.get("ir_abstain", 0))
    error_blocked = _safe_nonneg_int(data.get("error_blocked", 0))
    unavailable_blocked = _safe_nonneg_int(data.get("unavailable_blocked", 0))
    attempts = max(
        _safe_nonneg_int(data.get("attempts", 0)),
        live_pass + spoof_reject + ir_abstain + error_blocked + unavailable_blocked,
    )
    last_updated = data.get("last_updated_at")
    return {
        "tenant_id": tid,
        "telemetry_kind": "operational_unlabeled",
        "not_certification_evidence": True,
        "note": _OPERATIONAL_TELEMETRY_NOTE,
        "model_version": str(data.get("model_version") or PAD_MODEL),
        "model_sha256": str(data.get("model_sha256") or ""),
        "attempts": attempts,
        "live_pass": live_pass,
        "spoof_reject": spoof_reject,
        "ir_abstain": ir_abstain,
        "error_blocked": error_blocked,
        "unavailable_blocked": unavailable_blocked,
        "last_updated_at": str(last_updated) if last_updated else None,
    }


@dataclass(frozen=True)
class LabeledPADSample:
    """One ground-truth labeled sample for ISO/IEC 30107-3 PAD benchmark evaluation."""

    label: PADSampleLabel
    attack_species: str = "generic"
    crop_bgr: np.ndarray | None = None
    predicted_status: PADStatus | None = None
    live_prob: float | None = None


@dataclass(frozen=True)
class PADEvaluationReport:
    """Labeled ISO/IEC 30107-3 PAD benchmark evaluation report with 95% Wilson CIs."""

    dataset_id: str
    model_version: str
    model_sha256: str
    evaluated_at: str
    evaluation_kind: Literal["labeled_benchmark"]
    ir_policy: PADIRPolicy
    total_samples: int
    bona_fide_count: int
    bona_fide_rejected: int
    attack_count: int
    attack_accepted: int
    worst_attack_species: str | None
    apcer: float
    apcer_ci95: tuple[float, float]
    overall_attack_accept_rate: float
    overall_attack_accept_ci95: tuple[float, float]
    bpcer: float
    bpcer_ci95: tuple[float, float]
    acer: float
    abstain_count: int
    error_count: int
    attack_species_breakdown: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "model_version": self.model_version,
            "model_sha256": self.model_sha256,
            "evaluated_at": self.evaluated_at,
            "evaluation_kind": self.evaluation_kind,
            "ir_policy": self.ir_policy,
            "total_samples": self.total_samples,
            "bona_fide_count": self.bona_fide_count,
            "bona_fide_rejected": self.bona_fide_rejected,
            "attack_count": self.attack_count,
            "attack_accepted": self.attack_accepted,
            "worst_attack_species": self.worst_attack_species,
            "apcer": self.apcer,
            "apcer_ci95": list(self.apcer_ci95),
            "overall_attack_accept_rate": self.overall_attack_accept_rate,
            "overall_attack_accept_ci95": list(self.overall_attack_accept_ci95),
            "bpcer": self.bpcer,
            "bpcer_ci95": list(self.bpcer_ci95),
            "acer": self.acer,
            "abstain_count": self.abstain_count,
            "error_count": self.error_count,
            "attack_species_breakdown": {
                species: {
                    **metrics,
                    "apcer_ci95": list(metrics["apcer_ci95"]),
                }
                for species, metrics in self.attack_species_breakdown.items()
            },
        }


def evaluate_labeled_pad_dataset(
    samples: Sequence[LabeledPADSample],
    *,
    dataset_id: str,
    model_version: str = PAD_MODEL,
    model_sha256: str = "",
    pad_gate: MiniFASNetPAD | None = None,
    ir_policy: PADIRPolicy = "abstain_block",
    camera_id: int = 0,
) -> PADEvaluationReport:
    """Evaluate a ground-truth labeled PAD dataset per ISO/IEC 30107-3.

    Computes:
    - ``apcer``: worst-case Presentation Attack Instrument (PAI) species
      acceptance rate ``max_s (accepted_s / total_s)`` and its 95% Wilson CI.
    - ``overall_attack_accept_rate`` and its 95% Wilson CI across all attacks.
    - ``bpcer``: ``bona_fide_rejected_or_abstained / bona_fide_count`` and its
      95% Wilson CI (IR abstention under ``abstain_block`` counts as rejected
      for bona-fide samples and as blocked/not-accepted for attacks).
    - ``acer``: ``(apcer + bpcer) / 2.0``.

    When evaluating crops through *pad_gate*, passes ``tenant_id=None`` so
    benchmark runs never pollute live operational telemetry.
    """
    if not samples:
        raise ValueError("samples must contain at least one LabeledPADSample")
    if not dataset_id or not str(dataset_id).strip():
        raise ValueError("dataset_id must be non-empty")
    if ir_policy not in VALID_PAD_IR_POLICIES:
        raise ValueError(f"Unsupported ir_policy: {ir_policy!r}")

    eff_model_version = str(model_version or (pad_gate.model_version if pad_gate is not None else PAD_MODEL))
    eff_model_sha256 = str(model_sha256 or (pad_gate.model_sha256 if pad_gate is not None else ""))

    bona_fide_count = 0
    bona_fide_rejected = 0
    attack_count = 0
    attack_accepted = 0
    abstain_count = 0
    error_count = 0
    species_stats: dict[str, dict[str, int]] = {}

    for idx, sample in enumerate(samples):
        if sample.label not in VALID_PAD_LABELS:
            raise ValueError(f"Sample {idx}: unsupported label {sample.label!r}")

        if sample.crop_bgr is not None and pad_gate is not None:
            res = pad_gate.check_liveness(
                camera_id,
                sample.crop_bgr,
                tenant_id=None,
                ir_policy=ir_policy,
            )
            pred_status: PADStatus = res.status
            accepted_as_live = bool(res.is_live)
        elif sample.predicted_status is not None:
            if sample.predicted_status not in VALID_PAD_STATUSES:
                raise ValueError(
                    f"Sample {idx}: unsupported predicted_status {sample.predicted_status!r}"
                )
            pred_status = sample.predicted_status
            if pred_status == "live":
                accepted_as_live = True
            elif pred_status == "ir_abstain":
                accepted_as_live = ir_policy == "allow_ir_exempt"
            else:
                accepted_as_live = False
        else:
            raise ValueError(
                f"Sample {idx}: provide either predicted_status or (crop_bgr with pad_gate)"
            )

        if pred_status == "ir_abstain":
            abstain_count += 1
        elif pred_status == "error":
            error_count += 1

        if sample.label == "bona_fide":
            bona_fide_count += 1
            if not accepted_as_live:
                bona_fide_rejected += 1
        else:
            attack_count += 1
            species = (sample.attack_species or "").strip() or "generic"
            entry = species_stats.setdefault(
                species,
                {"total": 0, "accepted": 0, "rejected": 0, "abstain_count": 0, "error_count": 0},
            )
            entry["total"] += 1
            if accepted_as_live:
                attack_accepted += 1
                entry["accepted"] += 1
            else:
                entry["rejected"] += 1
            if pred_status == "ir_abstain":
                entry["abstain_count"] += 1
            elif pred_status == "error":
                entry["error_count"] += 1

    attack_species_breakdown: dict[str, dict[str, Any]] = {}
    worst_species: str | None = None
    worst_rate = -1.0
    worst_accepted = 0
    worst_total = 0

    for species in sorted(species_stats):
        st = species_stats[species]
        sp_total = st["total"]
        sp_accepted = st["accepted"]
        sp_rate = sp_accepted / sp_total if sp_total > 0 else 0.0
        sp_ci = wilson_ci(sp_accepted, sp_total)
        attack_species_breakdown[species] = {
            "total": sp_total,
            "accepted": sp_accepted,
            "rejected": st["rejected"],
            "abstain_count": st["abstain_count"],
            "error_count": st["error_count"],
            "apcer": sp_rate,
            "apcer_ci95": sp_ci,
        }
        if (
            worst_species is None
            or sp_rate > worst_rate
            or (sp_rate == worst_rate and sp_total > worst_total)
        ):
            worst_species = species
            worst_rate = sp_rate
            worst_accepted = sp_accepted
            worst_total = sp_total

    if attack_count > 0 and worst_species is not None:
        apcer = worst_accepted / worst_total
        apcer_ci95 = wilson_ci(worst_accepted, worst_total)
        overall_attack_accept_rate = attack_accepted / attack_count
        overall_attack_accept_ci95 = wilson_ci(attack_accepted, attack_count)
    else:
        apcer = 0.0
        apcer_ci95 = wilson_ci(0, 0)
        overall_attack_accept_rate = 0.0
        overall_attack_accept_ci95 = wilson_ci(0, 0)

    if bona_fide_count > 0:
        bpcer = bona_fide_rejected / bona_fide_count
        bpcer_ci95 = wilson_ci(bona_fide_rejected, bona_fide_count)
    else:
        bpcer = 0.0
        bpcer_ci95 = wilson_ci(0, 0)

    acer = (apcer + bpcer) / 2.0

    return PADEvaluationReport(
        dataset_id=str(dataset_id).strip(),
        model_version=eff_model_version,
        model_sha256=eff_model_sha256,
        evaluated_at=datetime.now(timezone.utc).isoformat(),
        evaluation_kind="labeled_benchmark",
        ir_policy=ir_policy,
        total_samples=len(samples),
        bona_fide_count=bona_fide_count,
        bona_fide_rejected=bona_fide_rejected,
        attack_count=attack_count,
        attack_accepted=attack_accepted,
        worst_attack_species=worst_species,
        apcer=apcer,
        apcer_ci95=apcer_ci95,
        overall_attack_accept_rate=overall_attack_accept_rate,
        overall_attack_accept_ci95=overall_attack_accept_ci95,
        bpcer=bpcer,
        bpcer_ci95=bpcer_ci95,
        acer=acer,
        abstain_count=abstain_count,
        error_count=error_count,
        attack_species_breakdown=attack_species_breakdown,
    )


@dataclass(frozen=True)
class PADResult:
    is_live: bool
    liveness_score: float = 0.0
    spoof_prob: float = 0.0
    reason: str = ""
    status: PADStatus = "live"
    is_ir_abstain: bool = False
    model_version: str = PAD_MODEL
    model_sha256: str = ""
    latency_ms: float = 0.0

    @property
    def live_prob(self) -> float:
        """Alias for ``liveness_score``."""
        return self.liveness_score


def is_ir_monochrome(crop_bgr: np.ndarray, *, max_channel_diff: float = 4.0) -> bool:
    """Return True when *crop_bgr* is monochrome or near-monochrome (e.g., IR night vision).

    Uses both the mean and 95th percentile of ``max(|B-G|, |G-R|, |B-R|)`` so
    slight codec noise or tiny colored overlays do not mask monochrome IR feeds,
    while genuine RGB skin/scene crops remain clearly distinguishable.
    """
    arr = np.asarray(crop_bgr)
    if arr.size == 0:
        return True
    if arr.ndim < 3 or arr.shape[2] == 1:
        return True
    if arr.shape[2] < 3:
        return True
    b = arr[..., 0].astype(np.int16)
    g = arr[..., 1].astype(np.int16)
    r = arr[..., 2].astype(np.int16)
    diff = np.maximum(np.maximum(np.abs(b - g), np.abs(g - r)), np.abs(b - r))
    mean_diff = float(np.mean(diff))
    p95_diff = float(np.percentile(diff, 95))
    return mean_diff <= max_channel_diff and p95_diff <= max_channel_diff


def extract_pad_crop(
    frame_bgr: np.ndarray,
    bbox: Sequence[float] | None,
    *,
    scale: float = 2.7,
    fallback: np.ndarray | None = None,
) -> np.ndarray:
    """Extract a ``scale``-expanded BGR context crop around *bbox* for MiniFASNet-V2.

    MiniFASNet-V2 (``2.7_80x80``) relies on surrounding background/bezel cues
    around the face bounding box to distinguish live faces from printed photos
    or replay screens. Falls back cleanly to *fallback* (or *frame_bgr*) when
    *bbox* is missing or degenerate.
    """
    arr = np.asarray(frame_bgr)
    if bbox is None or arr.ndim < 2 or arr.shape[0] < 4 or arr.shape[1] < 4:
        return fallback if fallback is not None else arr
    try:
        x1, y1, x2, y2 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (IndexError, TypeError, ValueError):
        return fallback if fallback is not None else arr
    box_w = x2 - x1
    box_h = y2 - y1
    if box_w < 4.0 or box_h < 4.0:
        return fallback if fallback is not None else arr
    src_h, src_w = arr.shape[:2]
    eff_scale = min((src_h - 1) / box_h, (src_w - 1) / box_w, float(scale))
    eff_scale = max(1.0, eff_scale)
    new_w = box_w * eff_scale
    new_h = box_h * eff_scale
    cx = x1 + box_w / 2.0
    cy = y1 + box_h / 2.0
    nx1 = max(0, int(round(cx - new_w / 2.0)))
    ny1 = max(0, int(round(cy - new_h / 2.0)))
    nx2 = min(src_w, int(round(cx + new_w / 2.0)))
    ny2 = min(src_h, int(round(cy + new_h / 2.0)))
    if nx2 - nx1 < 8 or ny2 - ny1 < 8:
        return fallback if fallback is not None else arr
    return arr[ny1:ny2, nx1:nx2]


def _deterministic_health_probe_bgr() -> np.ndarray:
    """Build a deterministic non-monochrome 80x80 RGB/BGR probe for startup self-testing."""
    y_grad = np.linspace(32, 224, _INPUT_H, dtype=np.uint8)[:, None]
    x_grad = np.linspace(24, 216, _INPUT_W, dtype=np.uint8)[None, :]
    b = np.broadcast_to(y_grad, (_INPUT_H, _INPUT_W)).copy()
    g = np.broadcast_to(x_grad, (_INPUT_H, _INPUT_W)).copy()
    r = np.clip(255 - ((b.astype(np.int16) + g.astype(np.int16)) // 2), 16, 240).astype(np.uint8)
    return np.stack([b, g, r], axis=-1)


def _softmax(logits: np.ndarray) -> np.ndarray:
    arr = np.asarray(logits, dtype=np.float64).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError("PAD model returned empty or non-finite logits")
    shifted = arr - np.max(arr)
    exps = np.exp(shifted)
    total = float(np.sum(exps))
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError("PAD softmax normalization failed")
    return exps / total


class MiniFASNetPAD:
    """Anti-spoofing liveness gate bound strictly to ``CUDAExecutionProvider`` & P2 wipe."""

    def __init__(
        self,
        *,
        session: Any,
        model_path: str = "minifasnet_v2_80x80.onnx",
        model_version: str = PAD_MODEL,
        model_sha256: str = "",
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        liveness_threshold: float = 0.75,
        ir_policy: PADIRPolicy = "abstain_block",
        max_ir_channel_diff: float = 4.0,
        live_index: int | None = None,
    ) -> None:
        if ir_policy not in VALID_PAD_IR_POLICIES:
            raise ValueError(f"Unsupported pad_ir_policy: {ir_policy!r}")
        self._session = ensure_gpu_session(session, model_path)
        self.model_path = str(model_path)
        self.model_version = str(model_version)
        self.model_sha256 = str(model_sha256)
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self.liveness_threshold = float(liveness_threshold)
        self.ir_policy: PADIRPolicy = ir_policy
        self.max_ir_channel_diff = float(max_ir_channel_diff)
        self._live_index = int(
            PAD_OUTPUT_CONVENTION["live_index"] if live_index is None else live_index
        )
        self.healthy: bool = True
        self.health_checked: bool = False
        self.last_health_error: str | None = None
        self._reserved_tag = "minifasnet_pad"
        self._reserved_mb = 0
        if self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(SLOT_FACE_ORT_P2, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb
        self._scratch_buffers: dict[int, np.ndarray] = {}

    @classmethod
    def from_models_dir(
        cls,
        models_dir: Path | str,
        *,
        device_id: int = 0,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        liveness_threshold: float = 0.75,
        ir_policy: PADIRPolicy = "abstain_block",
        expected_sha256: str | None = None,
        allow_unpinned_dev: bool = False,
        session_factory: Callable[[Path], Any] | None = None,
    ) -> MiniFASNetPAD:
        """Verify the pinned PAD model, build its CUDA session, and run startup ``health_check()``."""
        path = verify_pad_model(
            models_dir,
            name=PAD_MODEL,
            expected_sha256=expected_sha256,
            allow_unpinned_dev=allow_unpinned_dev,
        )
        spec = PAD_MODELS[PAD_MODEL]
        live_index = (spec.metadata or {}).get("live_index", PAD_OUTPUT_CONVENTION["live_index"])
        digest = sha256_file(path)
        if session_factory is not None:
            session = session_factory(path)
        else:
            session = create_cuda_session(
                path,
                device_id=device_id,
                provider_options={"gpu_mem_limit": max(16, int(vram_budget_mb)) * 1024 * 1024},
            )
        pad = cls(
            session=session,
            model_path=str(path),
            model_version=spec.name,
            model_sha256=digest,
            vram_ledger=vram_ledger,
            vram_budget_mb=vram_budget_mb,
            liveness_threshold=liveness_threshold,
            ir_policy=ir_policy,
            live_index=int(live_index),
        )
        if not pad.health_check():
            err = pad.last_health_error or "PAD startup health check failed"
            pad.close()
            raise RuntimeError(f"PAD health check failed: {err}")
        return pad

    def _ensure_scratch(self, camera_id: int) -> np.ndarray:
        cam = int(camera_id)
        buf = self._scratch_buffers.get(cam)
        if buf is None:
            buf = np.zeros((1, 3, _INPUT_H, _INPUT_W), dtype=np.float32)
            self._scratch_buffers[cam] = buf
            if self.vram_ledger is not None:
                self.vram_ledger.register_p2_buffer(cam, _SCRATCH_NAME, buf)
        return buf

    def _prepare_tensor(self, crop_bgr: np.ndarray, out: np.ndarray) -> np.ndarray:
        # Upstream minivision-ai/Silent-Face-Anti-Spoofing 2.7_80x80_MiniFASNetV2
        # expects 80x80 BGR float32 pixels in [0.0, 255.0], NCHW layout.
        resized = cv2.resize(crop_bgr, (_INPUT_W, _INPUT_H), interpolation=cv2.INTER_AREA)
        out[0, ...] = np.transpose(resized.astype(np.float32), (2, 0, 1))
        return out

    def health_check(self) -> bool:
        """Run a deterministic non-monochrome 80x80 RGB self-test against the ORT session."""
        probe_bgr = _deterministic_health_probe_bgr()
        assert not is_ir_monochrome(probe_bgr, max_channel_diff=self.max_ir_channel_diff)
        probe_tensor = np.zeros((1, 3, _INPUT_H, _INPUT_W), dtype=np.float32)
        try:
            self._prepare_tensor(probe_bgr, probe_tensor)
            inputs = self._session.get_inputs()
            if not inputs:
                raise RuntimeError("PAD session exposes no inputs")
            inp_name = inputs[0].name
            outputs = self._session.run(None, {inp_name: probe_tensor})
            if not outputs:
                raise RuntimeError("PAD session returned no outputs")
            probs = _softmax(outputs[0])
            if probs.size < 2 or self._live_index >= probs.size:
                raise ValueError(
                    f"PAD output shape mismatch: expected >= {self._live_index + 1} classes, "
                    f"got {probs.size}"
                )
            live_prob = float(probs[self._live_index])
            if not (0.0 <= live_prob <= 1.0):
                raise ValueError(f"PAD live probability out of range: {live_prob}")
            self.healthy = True
            self.health_checked = True
            self.last_health_error = None
            return True
        except Exception as exc:
            self.healthy = False
            self.health_checked = True
            self.last_health_error = str(exc).splitlines()[0][:240] or exc.__class__.__name__
            logger.warning("MiniFASNetPAD health check failed: %s", self.last_health_error)
            return False

    def _record_operational_outcome(self, tenant_id: int | None, outcome: PADOutcome) -> None:
        if tenant_id is None:
            return
        get_pad_operational_telemetry().record(
            tenant_id,
            outcome,
            model_version=self.model_version,
            model_sha256=self.model_sha256,
        )

    def check_liveness(
        self,
        camera_id: int,
        crop_bgr: np.ndarray,
        *,
        tenant_id: int | None = None,
        ir_policy: PADIRPolicy | None = None,
        ir_mode_verified: bool = False,
    ) -> PADResult:
        """Run MiniFASNet-V2 PAD over an 80x80 face crop while P2 biometric gate is open."""
        started = time.perf_counter()
        cam = int(camera_id)
        if self.vram_ledger is not None:
            self.vram_ledger.record_p2_kernel(cam, count=1)

        eff_ir_policy: PADIRPolicy = self.ir_policy if ir_policy is None else ir_policy
        if eff_ir_policy not in VALID_PAD_IR_POLICIES:
            eff_ir_policy = "abstain_block"

        if is_ir_monochrome(crop_bgr, max_channel_diff=self.max_ir_channel_diff):
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            self._record_operational_outcome(tenant_id, "ir_abstain")
            # Never let monochrome pixels alone bypass PAD under allow_ir_exempt;
            # require explicit verified camera IR-mode metadata.
            if eff_ir_policy == "allow_ir_exempt" and ir_mode_verified is True:
                return PADResult(
                    is_live=True,
                    liveness_score=0.0,
                    spoof_prob=0.0,
                    reason="pad_ir_exempt",
                    status="ir_abstain",
                    is_ir_abstain=True,
                    model_version=self.model_version,
                    model_sha256=self.model_sha256,
                    latency_ms=latency_ms,
                )
            reason = (
                "pad_ir_unverified_abstain"
                if eff_ir_policy == "allow_ir_exempt"
                else "pad_ir_abstain"
            )
            return PADResult(
                is_live=False,
                liveness_score=0.0,
                spoof_prob=0.0,
                reason=reason,
                status="ir_abstain",
                is_ir_abstain=True,
                model_version=self.model_version,
                model_sha256=self.model_sha256,
                latency_ms=latency_ms,
            )

        try:
            buf = self._ensure_scratch(cam)
            self._prepare_tensor(crop_bgr, buf)
            inp_name = self._session.get_inputs()[0].name
            logits = self._session.run(None, {inp_name: buf})[0]
            probs = _softmax(logits)
            # MiniFASNet-v2 3-class convention: index 1 = live face, indices {0, 2} = spoof print/replay
            if probs.size > self._live_index:
                live_prob = float(probs[self._live_index])
            elif probs.size >= 2:
                live_prob = float(probs[1])
            else:
                live_prob = float(probs[0])
            spoof_prob = float(max(0.0, min(1.0, 1.0 - live_prob)))

            is_live = live_prob >= self.liveness_threshold
            status: PADStatus = "live" if is_live else "spoof"
            reason = "live_face" if is_live else f"pad_spoof_rejected({live_prob:.2f})"
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            self._record_operational_outcome(tenant_id, "live_pass" if is_live else "spoof_reject")
            return PADResult(
                is_live=is_live,
                liveness_score=round(live_prob, 4),
                spoof_prob=round(spoof_prob, 4),
                reason=reason,
                status=status,
                is_ir_abstain=False,
                model_version=self.model_version,
                model_sha256=self.model_sha256,
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            logger.warning(
                "MiniFASNetPAD inference failed (camera_id=%s, tenant_id=%s): %s",
                cam,
                tenant_id,
                exc,
            )
            self._record_operational_outcome(tenant_id, "error_blocked")
            return PADResult(
                is_live=False,
                liveness_score=0.0,
                spoof_prob=1.0,
                reason="pad_inference_error",
                status="error",
                is_ir_abstain=False,
                model_version=self.model_version,
                model_sha256=self.model_sha256,
                latency_ms=latency_ms,
            )

    def close(self) -> None:
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_FACE_ORT_P2, self._reserved_tag)
            self._reserved_mb = 0
