"""Early Warning pattern stage: shared by all cameras of one inference process
(one GPU session).

Per inference frame and camera (main loop, cheap):

1. boxes of **confirmed** person tracks → :class:`~.gate.InteractionGate`
   (proximity / approach / weapon-like / person-down / crowd);
2. pose results of earlier frames are taken from the pose worker (results
   older than 500 ms are discarded, never drawn) and appended to per-person
   :class:`~.history.KeypointHistory` (One-Euro smoothed);
3. :class:`~.burst.BurstScheduler` decides whether to pose this frame (global
   crops/s budget, burst slots, thermal, loop-p95 shedding); crops are queued
   to the pose worker thread (≤ 2 batches, drop-oldest);
4. allowlisted features → :func:`~.scoring.score_pattern` →
   :class:`~.scoring.EventGate` (persistence, cooldown, shadow cap);
5. fired events are published **signed** on ``sentinel:patterns``
   (:mod:`sentinel.patterns.messages`), or spooled on Redis failure;
6. a compact ``pt`` layer is returned for the live perception packet and the
   model trace gets stage ``"pattern"`` lines.

Privacy: tracker ids are used only as in-memory keys here. No packet, trace
line, status blob or event carries a track id, identity, crop or embedding.
This package never imports face identity modules or reads ``faces:resolved:*``.

GPU only: if the pose model cannot run on ``CUDAExecutionProvider`` the stage
reports ``not running: <reason>`` and does nothing; YOLO and faces continue.

Status blob
-----------
Every ~5 s the runtime calls :meth:`PatternStage.publish_status`, which writes
JSON to the **main** Redis key ``sentinel:patterns:status`` (``SET … EX 30``)
— read by ``GET /api/patterns/status``. Schema (version 1)::

    {
      "v": 1,
      "updated_at": 1797000000.0,            # epoch seconds
      "enabled": true,                       # patterns.enabled (config kill switch)
      "running": true,                       # pose engine loaded on CUDA and breaker not open
      "reason": null,                        # redacted "not running" reason, else null
      "provider": "CUDAExecutionProvider",   # null when not running
      "model": "rtmpose-t-body7@a6c2f6a3",   # catalog.MODEL_ID
      "model_sha256": "a6c2f6a3…a70f",       # full pinned hash of end2end.onnx
      "provenance": "pending_signoff",
      "scorer_version": "priors-2026-12-15",
      "breaker": {"state": "closed|open|half_open", "backoff_s": 30.0,
                  "retry_in_s": null | float, "opened": 0},
      "last_error": null | "redacted text",
      "throttle": "normal|reduce|throttle|pause",
      "shed": false,                         # bursts shed for main-loop p95
      "cameras": {
        "<camera_id>": {
          "state": "off|idle|gate_open|burst",
          "in_burst": false,
          "gate_open": false,
          "effective_fps": 0.0,              # pose fps from posed capture timestamps
          "inference_fps": 0.0,              # inference fps from capture timestamps
          "shadow": false,
          "inactive": {"<pattern>": "<reason>"},   # see INACTIVE_REASONS
          "disabled": {"<pattern>": "<policy reason>"}  # from the settings push
        }
      },
      "metrics": { … same fields as the metrics hash below … }
    }

``inactive`` reasons: ``not_running`` (engine missing/breaker open),
``thermal`` (throttle/pause), ``load`` (bursts shed for loop p95), ``budget``
(no burst slot, or the budget's fps share is below the pattern minimum),
``low_fps`` (measured fps below the minimum, or > 50 % abstentions over 10 s;
this is ``inactive_low_fps``), ``insufficient_tracks`` / ``track_churn``
(crowd convergence). Patterns listed there never emit events.

Metrics
-------
The same counters are written to the hash ``sentinel:patterns:metrics``
(``HSET``, ``EXPIRE 120``; string values): ``pose_ms_p50``, ``pose_ms_p95``,
``crops_posed_per_s``, ``crops_posed_total``, ``crops_dropped_budget``,
``crops_dropped_queue``, ``crops_dropped_thermal``, ``crops_dropped_error``,
``crops_dropped_stale``, ``cameras_in_burst``, ``inactive_low_fps_count``,
``events_per_min``, ``events_total``, ``suppressed_cooldown``,
``suppressed_shadow_cap``, ``loop_p95_ms``, ``publish_errors``,
``spool_lines``, ``spool_overflow``, ``spool_dropped_stale``, ``stream_len``,
``burst_preemptions``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from sentinel.inference.zones import point_in_polygon
from sentinel.metrics.exporter import global_metrics_registry
from sentinel.patterns import features as feat
from sentinel.patterns import messages
from sentinel.patterns.baseline import MotionBaseline
from sentinel.patterns.burst import BurstScheduler
from sentinel.patterns.chaining import PrecursorChainTracker
from sentinel.patterns.catalog import (
    BURST_PRIORITY,
    MODEL_ID,
    PATTERNS,
    SCORER_VERSION,
    SIGNAL_LABELS,
    STAGE_CRITICAL,
    STAGE_EARLY_WARNING,
    STAGE_INFO,
    STAGE_RANK,
    WEAPON_CLASSES,
    WEAPON_DETECTOR_THRESHOLD,
)
from sentinel.patterns.gate import GateResult, Group, InteractionGate, PersonState, WeaponBox, WeaponValidator
from sentinel.patterns.history import KeypointHistory
from sentinel.patterns.manifest import POSE_MODEL, PRECURSOR_CLASSES
from sentinel.patterns.scoring import (
    EventGate,
    FireDecision,
    ScoreResult,
    SequentialRiskGate,
    score_pattern,
    threshold_for,
)
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.risk.conformal import ObservationUncertainty, classify_scene_regime
from sentinel.risk.drift import RiskDriftMonitor

logger = logging.getLogger(__name__)

STATUS_KEY = "sentinel:patterns:status"
STATUS_TTL_S = 30
METRICS_KEY = "sentinel:patterns:metrics"
METRICS_TTL_S = 120
RISK_CAMERA_KEY_PREFIX = "sentinel:risk:camera:"
RISK_CAMERA_TTL_S = 10
RISK_TRANSIENT_BACKOFF_S = 10.0
THROTTLE_KEY = "sentinel:control:throttle"
THROTTLE_POLL_S = 5.0
THROTTLE_KEEP_S = 30.0
STALE_RESULT_S = 0.5
STALE_STGCN_S = 2.0
MAX_CROPS_PER_FRAME = 16
MAX_SKELETONS = 4
WINDOW_S = 1.0
ABSTAIN_WINDOW_S = 10.0
ABSTAIN_RATIO = 0.5
ABSTAIN_MIN_ATTEMPTS = 5
LOW_FPS_GRACE_S = 1.5
WEAPON_CORROBORATION_S = 3.0
DWELL_GRACE_S = 2.0
CHURN_WINDOW_S = 5.0
SPOOL_DIRNAME = "pattern-spool"
INACTIVE_REASONS = ("not_running", "thermal", "load", "budget", "low_fps", "insufficient_tracks", "track_churn")
_PAIR_PATTERNS = ("rapid_approach", "contact_impulse", "multi_person_rapid_movement")
_SOLO_PATTERNS = ("concealment_egress", "evasive_shielding")
_TAILGATE_ZONE_KINDS = frozenset({"entry_line", "exit_zone"})
SOLO_CONCEAL_WINDOW_S = 2.5
SOLO_EVASIVE_WINDOW_S = 4.0
TAILGATE_WINDOW_S = 2.5

_REASON_TEXT = {
    "not_running": "pose model not running",
    "thermal": "thermal throttle (no pose bursts)",
    "load": "main loop under load (pose bursts shed)",
    "budget": "pose budget too small for the minimum frame rate",
    "low_fps": "insufficient frame rate",
    "insufficient_tracks": "needs at least 6 people tracked for 1 s",
    "track_churn": "too many people entering and leaving",
}


def redact(text: str | None) -> str | None:
    """Strip URLs, credentials and directory paths from an error for status/trace."""
    if not text:
        return None
    text = re.sub(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+", "<url>", str(text))
    text = re.sub(r"(?:/[^\s/:]+)+/([^\s/:]+)", r"\1", text)
    text = re.sub(r"(?i)(password|token|secret|key)=\S+", r"\1=<redacted>", text)
    return text.splitlines()[0][:200] if text else None


def risk_camera_key(camera_id: int) -> str:
    """Transient Redis key holding compact ``{epistemic_sd, max_log_e}`` telemetry (``EX=10``)."""
    return f"{RISK_CAMERA_KEY_PREFIX}{int(camera_id)}"


# ── publishing with an outage spool ───────────────────────────────────────


class PatternPublisher:
    """Sign at publish/drain time; spool unsigned payloads on Redis failure (F1, G1)."""

    def __init__(self, redis_client, spool_dir: Path | str, *, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis_client
        self.spool_dir = Path(spool_dir)
        self._clock = clock
        self.publish_errors = 0
        self.spool_overflow = 0
        self.spool_dropped_stale = 0
        self._lines: dict[int, int] = {}

    def _spool_path(self, camera_id: int) -> Path:
        return self.spool_dir / f"camera-{int(camera_id)}.jsonl"

    def _xadd(self, kind: str, camera_id: int, payload: dict) -> None:
        from sentinel.utils.envelope import build_envelope  # noqa: PLC0415

        fields = build_envelope(
            messages.PURPOSE, kind, camera_id, payload, msg_id=payload["msg_id"], ts=self._clock()
        )
        self._redis.xadd(messages.STREAM, fields, maxlen=messages.STREAM_MAXLEN, approximate=True)

    def publish(self, kind: str, camera_id: int, payload: dict) -> bool:
        try:
            self._xadd(kind, camera_id, payload)
        except Exception:
            self.publish_errors += 1
            self._spool(kind, camera_id, payload)
            return False
        self.drain()
        return True

    def _spool(self, kind: str, camera_id: int, payload: dict) -> None:
        path = self._spool_path(camera_id)
        try:
            self.spool_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.spool_dir, 0o700)
            if camera_id not in self._lines:
                self._lines[camera_id] = sum(1 for _ in path.open("rb")) if path.is_file() else 0
            if self._lines[camera_id] >= messages.SPOOL_MAX_LINES:
                self.spool_overflow += 1
                logger.error("Pattern spool is full for camera %s; event dropped", camera_id)
                return
            line = json.dumps(
                {"kind": kind, "camera_id": int(camera_id), "payload": payload, "spooled_at": self._clock()},
                separators=(",", ":"),
            )
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, (line + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(path, 0o600)
            self._lines[camera_id] += 1
        except OSError:
            self.spool_overflow += 1
            logger.exception("Pattern spool write failed for camera %s", camera_id)

    def spool_lines(self) -> int:
        return sum(self._lines.values())

    def drain(self) -> None:
        """Publish spooled payloads (fresh signature), drop > 15 min, purge the file."""
        if not self.spool_dir.is_dir():
            return
        for path in sorted(self.spool_dir.glob("camera-*.jsonl")):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            remaining: list[str] = []
            failed = False
            now = self._clock()
            for line in lines:
                if failed:
                    remaining.append(line)
                    continue
                try:
                    entry = json.loads(line)
                    spooled_at = float(entry["spooled_at"])
                    kind = str(entry["kind"])
                    camera_id = int(entry["camera_id"])
                    payload = dict(entry["payload"])
                except (ValueError, KeyError, TypeError):
                    continue
                if now - spooled_at > messages.SPOOL_MAX_AGE_SECONDS:
                    self.spool_dropped_stale += 1
                    continue
                try:
                    self._xadd(kind, camera_id, payload)
                except Exception:
                    failed = True
                    remaining.append(line)
            try:
                if remaining:
                    tmp = path.with_suffix(".tmp")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write("\n".join(remaining) + "\n")
                    os.replace(tmp, path)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not rewrite pattern spool %s", path.name)
            cam = int(path.stem.split("-", 1)[1]) if path.stem.split("-", 1)[1].isdigit() else None
            if cam is not None:
                self._lines[cam] = len(remaining)
            if failed:
                return


# ── per-camera state ─────────────────────────────────────────────────────


@dataclass
class _CamState:
    gate: InteractionGate = field(default_factory=InteractionGate)
    weapons: WeaponValidator = field(default_factory=WeaponValidator)
    events: EventGate | None = None
    kp: dict[int, KeypointHistory] = field(default_factory=dict)
    violations: set[int] = field(default_factory=set)
    last_pose: dict[int, tuple[float, np.ndarray, np.ndarray, tuple]] = field(default_factory=dict)
    posed_ts: deque = field(default_factory=lambda: deque(maxlen=64))
    infer_ts: deque = field(default_factory=lambda: deque(maxlen=64))
    abstain: dict[str, deque] = field(default_factory=dict)
    stillness: dict[int, tuple[float, float]] = field(default_factory=dict)  # key -> (seconds, last ts)
    dwell: dict[tuple[int, int], tuple[float, float]] = field(default_factory=dict)  # (key, zone) -> (since, last)
    churn: deque = field(default_factory=deque)
    prev_keys: set[int] = field(default_factory=set)
    gate_open: bool = False
    in_burst: bool = False
    burst_since: float | None = None
    inactive: dict[str, str] = field(default_factory=dict)
    over: dict[str, bool] = field(default_factory=dict)
    weapon_corroborated_at: float = -math.inf
    frame_scores: list[tuple[tuple, str, float, float, str]] = field(default_factory=list)
    effective_fps: float = 0.0
    inference_fps: float = 0.0
    last_epistemic_sd: float = 0.0
    last_max_log_e: float = 0.0
    last_conformal_p: float = 1.0
    last_e_ratio: float = 0.0
    last_threshold_log_e: float = 2.9957
    last_stgcn_forecast: Any = None
    last_stgcn_ts: float = -math.inf
    last_pose_ms: float = 0.0
    last_risk_ms: float = 0.0
    last_stgcn_ms: float = 0.0


@dataclass
class PatternFrame:
    """What the pipeline gets back for one frame."""

    pt: dict | None = None
    events: list[dict] = field(default_factory=list)


def _fps(timestamps: Sequence[float], now_ts: float, window: float = 2.0) -> float:
    recent = [t for t in timestamps if now_ts - t <= window]
    if len(recent) < 3:
        return 0.0
    intervals = np.diff(np.array(recent))
    intervals = intervals[intervals > 0]
    if intervals.size == 0:
        return 0.0
    return float(1.0 / np.median(intervals))


def dedupe_cell(box, width: int, height: int) -> int:
    cx = (box[0] + box[2]) / 2.0 / max(width, 1)
    cy = (box[1] + box[3]) / 2.0 / max(height, 1)
    col = min(3, max(0, int(cx * 4)))
    row = min(3, max(0, int(cy * 4)))
    return row * 4 + col


class PatternStage:
    def __init__(
        self,
        *,
        worker=None,
        unavailable_reason: str | None = None,
        config=None,
        redis_client=None,
        transient_redis_client=None,
        enet_session=None,
        stgcn_forecaster=None,
        stgcn_shadow_mode: bool | None = None,
        stgcn_inactive_reason: str | None = None,
        chain_tracker: PrecursorChainTracker | None = None,
        drift_monitor: RiskDriftMonitor | None = None,
        spool_dir: Path | str | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        enabled: bool = True,
    ) -> None:
        from sentinel.config import PatternsConfig  # noqa: PLC0415

        self.config = config or PatternsConfig()
        self.worker = worker
        self.enabled = enabled
        self.unavailable_reason = None if worker is not None else (unavailable_reason or "pose model not loaded")
        self._clock = clock
        self._wall = wall_clock
        self._redis = redis_client
        self._transient_redis = transient_redis_client
        self._transient_error_at = -math.inf
        self._enet_session = enet_session
        self.stgcn_forecaster = stgcn_forecaster
        self.stgcn_shadow_mode: bool = (
            bool(getattr(self.config, "stgcn_shadow_mode", False))
            if stgcn_shadow_mode is None
            else bool(stgcn_shadow_mode)
        )
        self._stgcn_inactive_reason: str | None = (
            None
            if stgcn_forecaster is not None
            else (stgcn_inactive_reason or ("disabled" if not enabled else "not_provisioned"))
        )
        self._stgcn_shadow_forecasts: int = 0
        self._stgcn_shadow_confirmed: int = 0
        self.chain_tracker = chain_tracker if chain_tracker is not None else PrecursorChainTracker()
        self.drift_monitor = drift_monitor if drift_monitor is not None else RiskDriftMonitor()
        self.scheduler = BurstScheduler(
            budget_per_s=self.config.pose_budget_per_s,
            max_burst_cameras=self.config.max_burst_cameras,
            burst_max_fps=self.config.burst_max_fps,
            loop_p95_target_ms=self.config.loop_p95_target_ms,
            clock=clock,
        )
        self.baseline = MotionBaseline(redis_client, clock=clock)
        self.publisher = PatternPublisher(redis_client, spool_dir or Path("logs") / SPOOL_DIRNAME, clock=wall_clock)
        self._settings: dict[int, EffectivePatternSettings] = {}
        self._cams: dict[int, _CamState] = {}
        self._throttle = "normal"
        self._throttle_polled = -math.inf
        self._throttle_ok_at = clock()
        self.events_total = 0
        self._event_times: deque[float] = deque()
        self._stream_len: int | None = None
        self._lock = threading.RLock()

    # ── construction ────────────────────────────────────────────────────

    @classmethod
    def from_config(
        cls,
        config,
        *,
        device_id: int = 0,
        redis_client=None,
        session_factory=None,
        start_worker: bool = True,
        gpu_bus=None,
        vram_ledger=None,
    ) -> PatternStage:
        """Build the CUDA pose engine, or a stage that explains why it is not running."""
        patterns = config.patterns
        spool_dir = Path(config.storage.logs_dir) / SPOOL_DIRNAME
        transient_client = None
        try:
            from sentinel.utils.transient_redis import get_transient_redis  # noqa: PLC0415

            transient_client = get_transient_redis(config, socket_timeout=0.2)
        except Exception:
            transient_client = None
        common: dict[str, Any] = {
            "config": patterns,
            "redis_client": redis_client,
            "transient_redis_client": transient_client,
            "spool_dir": spool_dir,
        }
        if not patterns.enabled:
            return cls(
                unavailable_reason="early warning kill switch is engaged (patterns.enabled=false)",
                stgcn_inactive_reason="disabled",
                enabled=False,
                **common,
            )
        enet_sess = None
        try:
            from sentinel.risk.eprocess import ENetSession  # noqa: PLC0415
            from sentinel.risk.manifest import ENET_FILENAME, enet_model_provisioned, risk_models_dir  # noqa: PLC0415

            if enet_model_provisioned(config):
                enet_pubkey_pem: bytes | None = None
                enet_pubkey_path_raw = getattr(patterns, "enet_signing_public_key_path", None)
                enet_require_sig = bool(getattr(patterns, "enet_require_signature", False))
                if enet_pubkey_path_raw:
                    try:
                        enet_pubkey_pem = Path(str(enet_pubkey_path_raw)).read_bytes()
                    except OSError as key_exc:
                        raise RuntimeError(
                            f"E-Net signing public key unreadable: {key_exc}"
                        ) from key_exc
                    enet_require_sig = True
                enet_sess = ENetSession(
                    risk_models_dir(config) / ENET_FILENAME,
                    device_id=device_id,
                    signing_public_key_pem=enet_pubkey_pem,
                    require_signature=enet_require_sig,
                    vram_ledger=vram_ledger,
                )
        except Exception as exc:
            logger.info("Optional E-Net CUDA session not loaded (%s); running analytical e-process", redact(str(exc)))
            enet_sess = None
        common["enet_session"] = enet_sess
        stgcn_forecaster = None
        stgcn_inactive_reason: str | None = "not_provisioned"
        try:
            from sentinel.patterns.manifest import (  # noqa: PLC0415
                STGCNManifestError,
                stgcn_model_provisioned,
                verify_stgcn_artifact,
            )
            from sentinel.patterns.stgcn import CausalSTGCNForecaster  # noqa: PLC0415

            stgcn_path = stgcn_model_provisioned(config)
            if stgcn_path is not None:
                pubkey_pem: bytes | None = None
                pubkey_path_raw = getattr(patterns, "stgcn_signing_public_key_path", None)
                require_sig = bool(getattr(patterns, "stgcn_require_signature", False))
                require_eval_metrics = bool(getattr(patterns, "stgcn_require_eval_metrics", False))
                min_val_pr_auc = getattr(patterns, "stgcn_min_val_pr_auc", None)
                max_shadow_fpr = getattr(patterns, "stgcn_max_shadow_fpr", None)
                if pubkey_path_raw:
                    try:
                        pubkey_pem = Path(str(pubkey_path_raw)).read_bytes()
                    except OSError as key_exc:
                        raise STGCNManifestError(
                            f"ST-GCN signing public key unreadable: {key_exc}"
                        ) from key_exc
                    require_sig = True
                if require_eval_metrics or min_val_pr_auc is not None or max_shadow_fpr is not None:
                    verify_stgcn_artifact(
                        stgcn_path,
                        signing_public_key_pem=pubkey_pem,
                        require_signature=require_sig,
                        require_eval_metrics=require_eval_metrics,
                        min_val_pr_auc=min_val_pr_auc,
                        max_shadow_fpr=max_shadow_fpr,
                    )
                stgcn_forecaster = CausalSTGCNForecaster(
                    checkpoint_path=stgcn_path,
                    device_id=device_id,
                    vram_ledger=vram_ledger,
                    require_cuda=True,
                    require_verified=True,
                    signing_public_key_pem=pubkey_pem,
                    require_signature=require_sig,
                )
                stgcn_inactive_reason = None
        except Exception as exc:
            msg_low = str(exc).lower()
            exc_name = exc.__class__.__name__
            if exc_name == "GPUUnavailableError" or ("cuda" in msg_low and "unavailable" in msg_low):
                stgcn_inactive_reason = "cuda_unavailable"
            elif exc_name == "STGCNManifestError":
                if any(tok in msg_low for tok in ("signature", "signing", "fingerprint", "public key")):
                    stgcn_inactive_reason = "signature_verification_failed"
                elif any(tok in msg_low for tok in ("quality gate", "eval_metrics", "val_pr_auc", "shadow_fpr")):
                    stgcn_inactive_reason = "quality_gate_failed"
                else:
                    stgcn_inactive_reason = "manifest_verification_failed"
            else:
                stgcn_inactive_reason = "load_failed"
            logger.info("Optional ST-GCN forecaster not loaded (%s); skipping precursor head", redact(str(exc)))
            stgcn_forecaster = None
        common["stgcn_forecaster"] = stgcn_forecaster
        common["stgcn_inactive_reason"] = stgcn_inactive_reason
        try:
            from sentinel.patterns.manifest import pose_models_dir, resolve_pose_model  # noqa: PLC0415
            from sentinel.patterns.pose import PoseEngine, PoseWorker  # noqa: PLC0415

            path = resolve_pose_model(pose_models_dir(config))
            engine = PoseEngine(
                path,
                device_id=device_id,
                gpu_mem_limit_mb=patterns.pose_gpu_mem_limit_mb,
                vram_ledger=vram_ledger,
                session_factory=session_factory,
            )
            return cls(worker=PoseWorker(engine, gpu_bus=gpu_bus, start=start_worker), **common)
        except Exception as exc:  # missing model, no onnxruntime-gpu, no CUDA, bad outputs
            for res in (enet_sess, stgcn_forecaster):
                close_fn = getattr(res, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        logger.debug("Cleanup of optional risk resource failed", exc_info=True)
            common["enet_session"] = None
            if stgcn_forecaster is not None:
                common["stgcn_inactive_reason"] = "pose_unavailable"
            common["stgcn_forecaster"] = None
            reason = redact(str(exc)) or exc.__class__.__name__
            logger.warning("Early Warning pattern stage not running: %s", reason)
            return cls(unavailable_reason=reason, **common)

    @property
    def available(self) -> bool:
        return self.worker is not None and self.worker.running

    @property
    def reason(self) -> str | None:
        if self.worker is None:
            return self.unavailable_reason
        if not self.worker.running:
            return "pose circuit breaker open after repeated errors"
        return None

    def stop(self) -> None:
        if self.worker is not None:
            self.worker.stop()
        for res in (self._enet_session, self.stgcn_forecaster):
            close_fn = getattr(res, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.debug("Optional risk resource close failed", exc_info=True)
        if self.stgcn_forecaster is not None and self._stgcn_inactive_reason is None:
            self._stgcn_inactive_reason = "stopped"
        self.baseline.maybe_flush(force=True)

    # ── settings / controls ─────────────────────────────────────────────

    def set_settings(self, camera_id: int, settings: EffectivePatternSettings | None, trace=None) -> None:
        previous = self._settings.get(camera_id)
        if settings is None:
            self.forget(camera_id)
            return
        self._settings[camera_id] = settings
        if settings.enabled and settings.calibration:
            for pat_key, cal_params in settings.calibration.items():
                if (
                    cal_params.hessian_diag is not None
                    or cal_params.conformal_q is not None
                    or cal_params.eprocess_cfg is not None
                ):
                    self.set_risk_calibration(
                        camera_id,
                        pat_key,
                        hessian_inv=cal_params.hessian_diag,
                        conformal_q=cal_params.conformal_q,
                        eprocess_cfg=cal_params.eprocess_cfg,
                    )
            cam = self._cams.get(camera_id)
            if cam is not None and isinstance(cam.events, SequentialRiskGate):
                for existing_pat in list(cam.events.risk_metadata):
                    if existing_pat not in settings.calibration:
                        cam.events.risk_metadata.pop(existing_pat, None)
        else:
            cam = self._cams.get(camera_id)
            if cam is not None and isinstance(cam.events, SequentialRiskGate):
                cam.events.risk_metadata.clear()
        if trace is not None and (previous is None or previous.to_dict() != settings.to_dict()):
            on = [PATTERNS[k].label for k in PATTERNS if settings.pattern_on(k)]
            if not settings.enabled or not on:
                text = "pattern: Early Warning is off for this camera"
            elif not self.available:
                text = f"pattern: Early Warning enabled, but not running on this device: {self.reason}"
            else:
                mode = " · shadow mode (events logged, no alerts)" if settings.shadow else ""
                text = f"pattern: Early Warning on · {len(on)} pattern(s) · sensitivity {settings.sensitivity}{mode}"
            trace.emit("pattern", text, enabled=bool(settings.enabled and on), shadow=settings.shadow)

    def settings_for(self, camera_id: int) -> EffectivePatternSettings | None:
        return self._settings.get(camera_id)

    def forget(self, camera_id: int) -> None:
        with self._lock:
            self._settings.pop(camera_id, None)
            self._cams.pop(camera_id, None)
            self.scheduler.forget(camera_id)
            self.chain_tracker.forget_camera(camera_id)
            self.drift_monitor.reset(camera_id)

    def poll_throttle(self, redis_client, *, force: bool = False) -> str:
        """Poll ``sentinel:control:throttle`` every 5 s (F2).

        Missing key or Redis error → keep the last state for 30 s, then assume normal.
        """
        with self._lock:
            now = self._clock()
            if not force and now - self._throttle_polled < THROTTLE_POLL_S:
                return self._throttle
            self._throttle_polled = now
            try:
                raw = redis_client.get(THROTTLE_KEY)
            except Exception:
                raw = None
            if raw:
                self._throttle = raw.decode() if isinstance(raw, bytes) else str(raw)
                self._throttle_ok_at = now
            elif now - self._throttle_ok_at > THROTTLE_KEEP_S:
                self._throttle = "normal"
            self.scheduler.set_thermal(self._throttle)
            return self._throttle

    def record_loop_ms(self, ms: float) -> None:
        with self._lock:
            self.scheduler.record_loop_ms(ms)

    def wants_frames(self, camera_id: int) -> bool:
        """True while the camera is in a pose burst (runtime may bypass its frame divisor)."""
        with self._lock:
            return self.available and self.scheduler.in_burst(camera_id)

    def camera_epistemic_sd(self, camera_id: int) -> float:
        """Latest per-camera Laplace epistemic standard deviation (E2 -> E8 VoI signal)."""
        with self._lock:
            cam = self._cams.get(camera_id)
            return float(cam.last_epistemic_sd) if cam is not None else 0.0

    def camera_gpu_ms(self, camera_id: int) -> float:
        """Latest combined per-camera pose + risk + ST-GCN GPU latency in milliseconds."""
        with self._lock:
            cam = self._cams.get(camera_id)
            if cam is None:
                return 0.0
            return float(cam.last_pose_ms + cam.last_risk_ms + cam.last_stgcn_ms)

    def camera_risk_snapshot(self, camera_id: int) -> dict[str, float]:
        cam = self._cams.get(camera_id)
        if cam is None:
            return {"epistemic_sd": 0.0, "max_log_e": 0.0, "e_ratio": 0.0, "conformal_p": 1.0}
        return {
            "epistemic_sd": round(float(cam.last_epistemic_sd), 4),
            "max_log_e": round(float(cam.last_max_log_e), 4),
            "e_ratio": round(float(cam.last_e_ratio), 4),
            "conformal_p": round(float(cam.last_conformal_p), 4),
        }

    def drift_summary(self, *, camera_ids: Sequence[int] | None = None) -> dict[str, Any]:
        """Return aggregated streaming risk drift telemetry."""
        return self.drift_monitor.summary(camera_ids=camera_ids)

    def set_risk_calibration(
        self,
        camera_id: int,
        pattern: str,
        *,
        hessian_inv: dict[str, Any] | None = None,
        conformal_q: dict[str, Any] | None = None,
        eprocess_cfg: dict[str, Any] | None = None,
    ) -> None:
        cam = self._cams.setdefault(camera_id, self._new_cam())
        if isinstance(cam.events, SequentialRiskGate):
            cam.events.configure_pattern_risk(
                pattern,
                hessian_inv=hessian_inv,
                conformal_q=conformal_q,
                eprocess_cfg=eprocess_cfg,
            )

    def _publish_camera_risk(self, camera_id: int, cam: _CamState) -> None:
        if self._transient_redis is None:
            return
        now = self._clock()
        if now - self._transient_error_at < RISK_TRANSIENT_BACKOFF_S:
            return
        payload = json.dumps(
            {
                "epistemic_sd": round(float(cam.last_epistemic_sd), 4),
                "max_log_e": round(float(cam.last_max_log_e), 4),
            },
            separators=(",", ":"),
        )
        try:
            self._transient_redis.set(risk_camera_key(camera_id), payload, ex=RISK_CAMERA_TTL_S)
        except Exception:
            self._transient_error_at = now
            logger.debug("Could not publish transient camera risk for camera %s", camera_id, exc_info=True)

    # ── per frame ───────────────────────────────────────────────────────

    def process(
        self,
        camera_id: int,
        trace,
        frame: np.ndarray,
        tracks: Sequence[Any],
        weapons: Sequence[tuple[str, tuple[float, float, float, float], float]] = (),
        *,
        seq: int = 0,
        capture_ts: float | None = None,
    ) -> PatternFrame:
        with self._lock:
            out, pending_stgcn = self._process_unlocked(
                camera_id, trace, frame, tracks, weapons, seq=seq, capture_ts=capture_ts
            )
        if pending_stgcn is not None and self.stgcn_forecaster is not None:
            cam, skel_batch, pair_batch, stgcn_ts = pending_stgcn
            t0 = time.perf_counter()
            try:
                forecast = self.stgcn_forecaster.forecast(
                    camera_id,
                    skel_batch,
                    pair_features=pair_batch,
                    ts=stgcn_ts,
                )
            except Exception:
                logger.debug("ST-GCN precursor forecast skipped on camera %s", camera_id, exc_info=True)
                with self._lock:
                    if self._cams.get(camera_id) is cam:
                        cam.last_stgcn_ms = 0.0
            else:
                stgcn_ms = (time.perf_counter() - t0) * 1000.0
                with self._lock:
                    if self._cams.get(camera_id) is cam:
                        cam.last_stgcn_forecast = forecast
                        cam.last_stgcn_ts = stgcn_ts
                        cam.last_stgcn_ms = stgcn_ms
                        sg = self._stgcn_summary(forecast)
                        confirmed = getattr(forecast, "confirmed_precursor", None) is not None
                        if self.stgcn_shadow_mode:
                            self._stgcn_shadow_forecasts += 1
                            if confirmed:
                                self._stgcn_shadow_confirmed += 1
                            if trace is not None and sg is not None:
                                trace.emit_throttled(
                                    f"stgcn-shadow:{camera_id}",
                                    5.0,
                                    "pattern",
                                    f"pattern: stgcn shadow forecast {sg['top_precursor']} "
                                    f"ttc={sg['ttc_s']:.2f}s conf={sg['conf']:.2f}",
                                    stgcn_shadow=True,
                                    stgcn_precursor=sg["top_precursor"],
                                    stgcn_ttc_s=sg["ttc_s"],
                                    stgcn_conf=sg["conf"],
                                    stgcn_confirmed=confirmed,
                                )
                            if out.pt is not None:
                                out.pt.pop("sg", None)
                        elif sg is not None:
                            if out.pt is not None:
                                if "risk" in out.pt or cam.gate_open or confirmed:
                                    out.pt["sg"] = sg
                                else:
                                    out.pt.pop("sg", None)
                            elif confirmed:
                                settings = self._settings.get(camera_id)
                                pt_new: dict[str, Any] = {
                                    "sk": [],
                                    "inactive": sorted(
                                        p for p in cam.inactive if settings is not None and settings.pattern_on(p)
                                    ),
                                    "sg": sg,
                                }
                                if settings is not None and settings.shadow:
                                    pt_new["sh"] = True
                                out.pt = pt_new
                        elif out.pt is not None:
                            out.pt.pop("sg", None)
                        if (
                            out.pt is not None
                            and not out.pt.get("sk")
                            and "risk" not in out.pt
                            and "sg" not in out.pt
                            and not out.pt.get("inactive")
                        ):
                            out.pt = None
        return out

    def _process_unlocked(
        self,
        camera_id: int,
        trace,
        frame: np.ndarray,
        tracks: Sequence[Any],
        weapons: Sequence[tuple[str, tuple[float, float, float, float], float]] = (),
        *,
        seq: int = 0,
        capture_ts: float | None = None,
    ) -> tuple[PatternFrame, tuple[_CamState, np.ndarray, np.ndarray | None, float] | None]:
        out = PatternFrame()
        settings = self._settings.get(camera_id)
        if not self.enabled or settings is None or not any(settings.pattern_on(k) for k in PATTERNS):
            if camera_id in self._cams:
                self._cams.pop(camera_id, None)
                self.scheduler.forget(camera_id)
                self.chain_tracker.forget_camera(camera_id)
                self.drift_monitor.reset(camera_id)
            return out, None
        if not self.available:
            cam = self._cams.setdefault(camera_id, self._new_cam())
            cam.inactive = {k: "not_running" for k in PATTERNS if settings.pattern_on(k)}
            out.pt = self._pt(cam, settings, None, {}, capture_ts or 0.0) if cam.inactive else None
            return out, None
        cam = self._cams.setdefault(camera_id, self._new_cam())
        now = self._clock()
        ts = float(capture_ts) if capture_ts is not None else self._wall()
        height, width = frame.shape[:2]
        cam.infer_ts.append(ts)
        cam.inference_fps = _fps(cam.infer_ts, ts)

        persons = [self._person(t, now) for t in tracks if getattr(t, "class_name", "") == "person"]
        by_key = {p.key: p for p in persons}
        self._update_churn(cam, set(by_key), now)
        for p in persons:
            if p.gate_violation:
                cam.violations.add(p.key)
        for key in list(cam.kp):
            if key not in by_key:
                del cam.kp[key]
                cam.last_pose.pop(key, None)
                cam.stillness.pop(key, None)
                cam.violations.discard(key)

        valid_weapons: list[WeaponBox] = []
        if settings.pattern_on("weapon_near_hand"):
            raw = [
                WeaponBox(cls, tuple(float(v) for v in box), float(conf))
                for cls, box, conf in weapons
                if cls in settings.weapon_classes and cls in WEAPON_CLASSES and conf >= WEAPON_DETECTOR_THRESHOLD
            ]
            valid_weapons = cam.weapons.update(raw)
        crowd_on = settings.pattern_on("crowd_convergence") and settings.venue_crowd
        solo_on = settings.pattern_on("concealment_egress") or settings.pattern_on("evasive_shielding")
        gate = cam.gate.update(
            persons,
            valid_weapons,
            ts=ts,
            frame_w=width,
            frame_h=height,
            crowd_enabled=crowd_on,
            zones=settings.zones,
            solo_enabled=solo_on,
        )
        self._update_stillness(cam, persons, gate, ts)
        ingested_poses = self._ingest(cam, camera_id, ts, by_key)
        self._trace_gate(cam, trace, gate, settings)

        candidates = self._candidates(gate, settings)
        wanted = any(PATTERNS[p].keypoint_based for p in candidates)
        priority = min((BURST_PRIORITY[p] for p in candidates), default=99)
        pose_keys = self._pose_keys(gate, by_key)
        decision = self.scheduler.request(
            camera_id, wanted=wanted, priority=priority, crops=len(pose_keys), capture_ts=ts
        )
        if decision.pose_now and pose_keys:
            from sentinel.patterns.pose import build_job  # noqa: PLC0415

            worker_gpu_bus = getattr(self.worker, "gpu_bus", None)
            use_gpu_bus = worker_gpu_bus is not None
            frame_for_job: np.ndarray | None = frame
            if use_gpu_bus:
                get_gpu_frame = getattr(worker_gpu_bus, "get_frame_rgb_gpu", None)
                if callable(get_gpu_frame):
                    try:
                        has_slot = get_gpu_frame(camera_id, expected_seq=seq) is not None
                    except TypeError:
                        has_slot = get_gpu_frame(camera_id) is not None
                    if has_slot:
                        frame_for_job = None
            job = build_job(
                camera_id,
                seq,
                ts,
                frame_for_job,
                [(k, by_key[k].box) for k in pose_keys],
                use_gpu_bus=use_gpu_bus,
            )
            if job is not None:
                self.worker.submit(job)
        self._trace_burst(cam, trace, decision, wanted, now)
        cam.effective_fps = _fps(cam.posed_ts, ts) if decision.in_burst else 0.0

        motion_z = self._motion(camera_id, ts, persons, gate)
        cam.frame_scores = []
        inactive: dict[str, str] = {}
        fired: list[dict] = []
        live_keys: set[tuple[str, frozenset]] = set()
        frame_max_epi = 0.0
        frame_best_er = 0.0
        frame_best_cp = 1.0
        frame_best_thresh = cam.last_threshold_log_e
        frame_risk_ms = 0.0
        fresh_stgcn = self._fresh_stgcn_forecast(cam, ts)
        live_stgcn = None if self.stgcn_shadow_mode else fresh_stgcn
        for pattern in PATTERNS:
            if not settings.pattern_on(pattern):
                continue
            reason = self._inactive_reason(cam, pattern, decision, wanted, now)
            if reason in {"not_running", "thermal", "load", "budget"}:
                inactive[pattern] = reason
                continue
            evaluated = self._evaluate(
                cam, pattern, gate, by_key, settings, ts, motion_z, width, height, trace
            )
            reason = self._inactive_reason(cam, pattern, decision, wanted, now)
            if reason:
                inactive[pattern] = reason
                continue
            spec_p = PATTERNS[pattern]
            fps_p = cam.effective_fps if spec_p.keypoint_based else cam.inference_fps
            regime = classify_scene_regime(
                person_count=len(persons),
                effective_fps=fps_p if fps_p > 0.0 else spec_p.min_fps * 1.2,
                min_fps=spec_p.min_fps,
            )
            cal_p = settings.calibration.get(pattern)
            for group_key, union, result, stage in evaluated:
                live_keys.add((pattern, group_key))
                cam.frame_scores.append((union, pattern, result.score, result.threshold, stage))
                obs_unc = self._observation_uncertainty(cam, group_key, ts)
                t0_gpu = time.perf_counter()
                if isinstance(cam.events, SequentialRiskGate):
                    decision_fire = cam.events.observe(
                        result,
                        group=group_key,
                        capture_ts=ts,
                        stage=stage,
                        shadow=settings.shadow,
                        max_gap_s=spec_p.max_gap_s,
                        calibration=cal_p,
                        observation=obs_unc,
                        regime=regime,
                        stgcn_forecast=live_stgcn,
                    )
                else:
                    decision_fire = cam.events.observe(
                        result,
                        group=group_key,
                        capture_ts=ts,
                        stage=stage,
                        shadow=settings.shadow,
                        max_gap_s=spec_p.max_gap_s,
                    )
                risk_ms = (time.perf_counter() - t0_gpu) * 1000.0
                frame_risk_ms += risk_ms
                drift_snap = self.drift_monitor.observe(
                    camera_id,
                    pattern,
                    eta_eff=decision_fire.eta_eff,
                    is_ood=(decision_fire.reason == "ood_abstain"),
                    alpha_t=decision_fire.alpha_t,
                    alpha_target=decision_fire.alpha_target,
                )
                global_metrics_registry.set_risk_drift_state(camera_id, pattern, drift_snap.state_code)
                frame_max_epi = max(frame_max_epi, decision_fire.epistemic_sd)
                if decision_fire.e_ratio >= frame_best_er:
                    frame_best_er = decision_fire.e_ratio
                    frame_best_cp = decision_fire.conformal_p
                    frame_best_thresh = decision_fire.threshold_log_e or frame_best_thresh
                self._trace_crossing(cam, trace, pattern, result, group_key, decision_fire, risk_ms, ts=ts)
                if decision_fire.fire:
                    causal_window: list[dict[str, float]] | None = None
                    if isinstance(cam.events, SequentialRiskGate):
                        raw_hist = cam.events.eprocess.state_history((pattern, group_key))
                        if raw_hist:
                            causal_window = [
                                {k: round(float(v), 4) for k, v in wf.items()}
                                for wf in raw_hist[-8:]
                            ]
                    payload = self._fire(
                        camera_id,
                        settings,
                        result,
                        stage,
                        union,
                        len(group_key),
                        ts,
                        seq,
                        width,
                        height,
                        cam,
                        trace,
                        decision_fire.escalation,
                        decision_fire,
                        window_features=causal_window,
                        group_key=group_key,
                    )
                    if payload is not None:
                        fired.append(payload)
                    if pattern == "person_down":
                        for key in group_key:
                            cam.gate.resolve_down(key)
            if pattern == "crowd_convergence" and gate.crowd is not None and not any(
                p == pattern for p, _g in live_keys
            ):
                reason = self._crowd_reason(cam, persons)
                if reason:
                    inactive[pattern] = reason
        cam.events.prune(live_keys)
        cam.last_epistemic_sd = frame_max_epi
        cam.last_max_log_e = cam.events.max_log_e() if isinstance(cam.events, SequentialRiskGate) else 0.0
        cam.last_e_ratio = frame_best_er
        cam.last_conformal_p = frame_best_cp
        cam.last_threshold_log_e = frame_best_thresh
        cam.last_risk_ms = frame_risk_ms
        self._publish_camera_risk(camera_id, cam)
        pending_stgcn: tuple[_CamState, np.ndarray, np.ndarray | None, float] | None = None
        if self.stgcn_forecaster is not None and ingested_poses > 0 and cam.kp:
            prepared = self._prepare_stgcn_inputs(
                cam,
                group_size=float(max(len(by_key), len(cam.kp))),
            )
            if prepared is not None:
                skel_batch, pair_batch = prepared
                pending_stgcn = (cam, skel_batch, pair_batch, ts)
        if pending_stgcn is None:
            cam.last_stgcn_ms = 0.0
        self._trace_inactive(cam, trace, inactive, settings)
        cam.inactive = inactive
        out.events = fired
        out.pt = self._pt(cam, settings, gate, by_key, ts)
        return out, pending_stgcn

    @staticmethod
    def _prepare_stgcn_inputs(
        cam: _CamState,
        *,
        group_size: float | None = None,
    ) -> tuple[np.ndarray, np.ndarray | None] | None:
        """Build causally normalized solo ``(N, 24, 17, 3)`` and pairwise ``(P, 24, 8)`` ST-GCN tensors."""
        from sentinel.patterns.stgcn import (  # noqa: PLC0415
            PAIR_FEATURE_DIM,
            STGCN_TEMPORAL_WINDOW,
            build_causal_pair_features,
            causal_normalize_skeleton_sequence,
        )

        eligible: list[tuple[int, list[Any], np.ndarray]] = []
        for key in sorted(cam.kp):
            hist = cam.kp[key]
            samples = getattr(hist, "samples", None)
            if not samples or len(samples) < 4:
                continue
            recent = list(samples)[-STGCN_TEMPORAL_WINDOW:]
            raw_rows = np.empty((len(recent), 17, 3), dtype=np.float64)
            for idx, s in enumerate(recent):
                raw_rows[idx, :, :2] = np.asarray(s.kps, dtype=np.float64)
                raw_rows[idx, :, 2] = np.asarray(s.conf, dtype=np.float64)
            eligible.append((key, recent, raw_rows))
            if len(eligible) >= 8:
                break

        if not eligible:
            return None

        solo_seqs: list[np.ndarray] = []
        for _key, _recent, raw_rows in eligible:
            norm = causal_normalize_skeleton_sequence(raw_rows)
            if norm.shape[0] < STGCN_TEMPORAL_WINDOW:
                pad_t = STGCN_TEMPORAL_WINDOW - norm.shape[0]
                norm = np.pad(norm, ((pad_t, 0), (0, 0), (0, 0)), mode="constant")
            solo_seqs.append(norm)

        pair_seqs: list[np.ndarray] = []
        eff_group_size = float(len(cam.kp)) if group_size is None else float(group_size)
        if len(eligible) >= 2:
            for i in range(len(eligible)):
                _ka, rec_a, raw_a = eligible[i]
                ts_a = [float(s.ts) for s in rec_a]
                for j in range(i + 1, len(eligible)):
                    _kb, rec_b, raw_b = eligible[j]
                    ts_b = [float(s.ts) for s in rec_b]
                    aligned_a: list[np.ndarray] = []
                    aligned_b: list[np.ndarray] = []
                    aligned_ts: list[float] = []
                    b_idx = 0
                    for a_idx, ta in enumerate(ts_a):
                        while b_idx + 1 < len(ts_b) and abs(ts_b[b_idx + 1] - ta) <= abs(ts_b[b_idx] - ta):
                            b_idx += 1
                        if abs(ts_b[b_idx] - ta) <= 0.25:
                            aligned_a.append(raw_a[a_idx])
                            aligned_b.append(raw_b[b_idx])
                            aligned_ts.append(0.5 * (ta + ts_b[b_idx]))
                    if len(aligned_ts) >= 2:
                        pf = build_causal_pair_features(
                            np.stack(aligned_a, axis=0),
                            np.stack(aligned_b, axis=0),
                            np.asarray(aligned_ts, dtype=np.float64),
                            group_size=eff_group_size,
                        )
                        if pf.shape[0] < STGCN_TEMPORAL_WINDOW:
                            pad_p = STGCN_TEMPORAL_WINDOW - pf.shape[0]
                            pf = np.pad(pf, ((pad_p, 0), (0, 0)), mode="constant")
                        elif pf.shape[0] > STGCN_TEMPORAL_WINDOW:
                            pf = pf[-STGCN_TEMPORAL_WINDOW:]
                        if pf.shape == (STGCN_TEMPORAL_WINDOW, PAIR_FEATURE_DIM):
                            pair_seqs.append(pf)

        skel_batch = np.stack(solo_seqs, axis=0).astype(np.float32, copy=False)
        pair_batch = np.stack(pair_seqs, axis=0).astype(np.float32, copy=False) if pair_seqs else None
        return skel_batch, pair_batch

    # ── helpers ─────────────────────────────────────────────────────────

    def _new_cam(self) -> _CamState:
        return _CamState(
            events=SequentialRiskGate(
                cooldown_s=self.config.cooldown_s,
                shadow_cap_per_hour=self.config.shadow_events_per_camera_hour,
                clock=self._clock,
                enet_session=self._enet_session,
            )
        )

    def _observation_uncertainty(
        self, cam: _CamState, group_members: frozenset[int], ts: float
    ) -> ObservationUncertainty:
        confs: list[float] = []
        violation = False
        for key in group_members:
            if key < 0:
                continue
            if key in cam.violations:
                violation = True
            pose = cam.last_pose.get(key)
            if pose is not None and ts - pose[0] <= STALE_RESULT_S:
                arr = np.asarray(pose[2], dtype=np.float64)
                valid = arr[arr >= 0.3]
                if valid.size > 0:
                    confs.extend(float(v) for v in valid)
        mean_c = float(np.mean(confs)) if confs else 0.88
        min_c = float(np.min(confs)) if confs else 0.78
        return ObservationUncertainty(
            mahalanobis_ratio=1.25 if violation else 0.20,
            mean_kp_conf=mean_c,
            min_kp_conf=min_c,
            gate_violation=violation,
        )

    @staticmethod
    def _person(track, now: float) -> PersonState:
        velocity = getattr(track, "velocity", (0.0, 0.0))
        if not isinstance(velocity, tuple):
            velocity = (0.0, 0.0)
        return PersonState(
            key=int(track.track_id),
            box=tuple(float(v) for v in track.bbox),
            velocity=(float(velocity[0]), float(velocity[1])),
            age_s=max(0.0, now - float(getattr(track, "created_at", now))),
            gate_violation=bool(getattr(track, "gate_violation", False)),
        )

    def _update_churn(self, cam: _CamState, keys: set[int], now: float) -> None:
        changes = len(keys - cam.prev_keys) + len(cam.prev_keys - keys)
        if changes:
            cam.churn.append((now, changes))
        while cam.churn and now - cam.churn[0][0] > CHURN_WINDOW_S:
            cam.churn.popleft()
        cam.prev_keys = keys

    def _churn_ratio(self, cam: _CamState, count: int) -> float:
        return sum(c for _t, c in cam.churn) / max(1, count)

    def _update_stillness(self, cam: _CamState, persons: list[PersonState], gate: GateResult, ts: float) -> None:
        for p in persons:
            if p.key not in gate.down:
                cam.stillness.pop(p.key, None)
                continue
            seconds, last = cam.stillness.get(p.key, (0.0, ts))
            speed = math.hypot(*p.velocity) / p.height
            dt = max(0.0, ts - last)
            seconds = seconds + dt if speed < feat.STILL_SPEED else 0.0
            cam.stillness[p.key] = (seconds, ts)

    def _ingest(self, cam: _CamState, camera_id: int, ts: float, by_key: dict[int, PersonState]) -> int:
        ingested = 0
        pose_ms_total = 0.0
        for result in self.worker.poll(camera_id):
            if ts - result.capture_ts > STALE_RESULT_S:
                self.worker.counters.dropped["stale"] += len(result.keys)
                continue
            cam.posed_ts.append(result.capture_ts)
            pose_ms_total += max(0.0, float(getattr(result, "pose_ms", 0.0)))
            for i, key in enumerate(result.keys):
                if key not in by_key:
                    continue
                history = cam.kp.setdefault(key, KeypointHistory())
                history.add(
                    result.capture_ts,
                    result.keypoints[i],
                    result.scores[i],
                    result.boxes[i],
                    gate_violation=key in cam.violations,
                )
                cam.violations.discard(key)
                cam.last_pose[key] = (result.capture_ts, result.keypoints[i], result.scores[i], result.boxes[i])
                ingested += 1
        cam.last_pose_ms = pose_ms_total
        return ingested

    def _candidates(self, gate: GateResult, settings: EffectivePatternSettings) -> set[str]:
        out: set[str] = set()
        for group in gate.groups:
            if len(group.members) >= 2 and group.reasons & {"proximity", "approach"}:
                out.update(p for p in _PAIR_PATTERNS if settings.pattern_on(p))
                if settings.pattern_on("tailgating_bypass"):
                    out.add("tailgating_bypass")
            if "weapon" in group.reasons and settings.pattern_on("weapon_near_hand"):
                out.add("weapon_near_hand")
            if "solo_kinematic" in group.reasons:
                out.update(p for p in _SOLO_PATTERNS if settings.pattern_on(p))
        if gate.down and settings.pattern_on("person_down"):
            out.add("person_down")
        return out

    @staticmethod
    def _pose_keys(gate: GateResult, by_key: dict[int, PersonState]) -> list[int]:
        ordered: list[int] = []
        for group in sorted(gate.groups, key=lambda g: (-len(g.members), g.members)):
            for key in sorted(group.members, key=lambda k: -by_key[k].height if k in by_key else 0):
                if key in by_key and key not in ordered:
                    ordered.append(key)
        return ordered[:MAX_CROPS_PER_FRAME]

    def _motion(self, camera_id: int, ts: float, persons: list[PersonState], gate: GateResult) -> float:
        active = [p for g in gate.groups for p in persons if p.key in g.members] or persons
        if not active:
            return 0.0
        energy = float(np.mean([math.hypot(*p.velocity) / p.height for p in active]))
        z = self.baseline.observe(camera_id, ts, energy)
        self.baseline.maybe_flush()
        return z

    def _record_attempt(self, cam: _CamState, pattern: str, abstained: bool, now: float) -> None:
        # During initial burst warm-up (< LOW_FPS_GRACE_S), keypoint windows are still
        # filling to MIN_WINDOW_S; only count successes during warm-up, not gap abstentions.
        if abstained and (cam.burst_since is None or now - cam.burst_since < LOW_FPS_GRACE_S):
            return
        q = cam.abstain.setdefault(pattern, deque())
        q.append((now, abstained))
        while q and now - q[0][0] > ABSTAIN_WINDOW_S:
            q.popleft()

    def _inactive_reason(self, cam: _CamState, pattern: str, decision, wanted: bool, now: float) -> str | None:
        spec = PATTERNS[pattern]
        if not spec.keypoint_based:
            if pattern == "crowd_convergence" and 0 < cam.inference_fps < spec.min_fps and len(cam.infer_ts) >= 5:
                return "low_fps"
            return None
        if not self.available:
            return "not_running"
        blocked = self.scheduler.blocked_reason()
        if blocked in {"thermal", "load"}:
            return blocked
        if not (wanted or decision.in_burst):
            return None
        if not decision.in_burst:
            return "budget"
        if 0 < decision.target_fps < spec.min_fps:
            return "budget"
        if cam.burst_since is not None and now - cam.burst_since >= LOW_FPS_GRACE_S:
            if cam.effective_fps < spec.min_fps * 0.95:
                return "low_fps"
        attempts = cam.abstain.get(pattern) or ()
        if len(attempts) >= ABSTAIN_MIN_ATTEMPTS:
            ratio = sum(1 for _t, a in attempts if a) / len(attempts)
            if ratio > ABSTAIN_RATIO:
                return "low_fps"
        return None

    def _crowd_reason(self, cam: _CamState, persons: list[PersonState]) -> str | None:
        settled = [p for p in persons if p.age_s >= feat.CROWD_MIN_AGE_S]
        if len(settled) < feat.CROWD_MIN_TRACKS:
            return "insufficient_tracks"
        if self._churn_ratio(cam, len(persons)) > feat.CROWD_MAX_CHURN:
            return "track_churn"
        return None

    def _excluded(self, settings: EffectivePatternSettings, pattern: str, union, width: int, height: int) -> bool:
        cx = (union[0] + union[2]) / 2.0 / max(width, 1)
        cy = (union[1] + union[3]) / 2.0 / max(height, 1)
        for zone in settings.zones:
            if zone.kind != "pattern_exclusion" or len(zone.polygon) < 3:
                continue
            if zone.patterns and pattern not in zone.patterns:
                continue
            if point_in_polygon(cx, cy, [list(p) for p in zone.polygon]):
                return True
        return False

    def _windows(
        self,
        cam: _CamState,
        members,
        max_gap: float,
        ts: float,
        *,
        duration: float = WINDOW_S,
    ) -> dict[int, list]:
        out = {}
        for key in members:
            history = cam.kp.get(key)
            if history is None:
                continue
            seg = history.segment(max_gap, duration, now=ts)
            if len(seg) >= 2 and seg[-1].ts - seg[0].ts >= feat.MIN_WINDOW_S:
                out[key] = seg
        return out

    def _evaluate(
        self,
        cam: _CamState,
        pattern: str,
        gate: GateResult,
        by_key: dict[int, PersonState],
        settings: EffectivePatternSettings,
        ts: float,
        motion_z: float,
        width: int,
        height: int,
        trace,
    ):
        spec = PATTERNS[pattern]
        now = self._clock()
        calibration = settings.calibration.get(pattern)
        results = []

        def scored(group_members, union, features, stage, mean_override=None):
            if self._excluded(settings, pattern, union, width, height):
                trace.emit_throttled(
                    f"pattern-excl:{pattern}", 30.0, "pattern",
                    f"pattern: {spec.label} not scored: inside an exclusion zone", pattern=pattern,
                )
                return
            features = feat.check_allowlisted(features)
            result = score_pattern(pattern, features, sensitivity=settings.sensitivity,
                                   calibration=calibration, mean_override=mean_override)
            results.append((frozenset(group_members), union, result, stage))

        if pattern in _PAIR_PATTERNS:
            for group in gate.groups:
                if len(group.members) < 2 or not group.reasons & {"proximity", "approach"}:
                    continue
                windows = self._windows(cam, group.members, spec.max_gap_s, ts)
                if len(windows) < 2:
                    self._record_attempt(cam, pattern, True, now)
                    continue
                if pattern == "rapid_approach":
                    features = feat.rapid_approach(windows, motion_z)
                elif pattern == "contact_impulse":
                    features = feat.contact_impulse(windows)
                else:
                    features = feat.multi_person_rapid_movement(windows, motion_z)
                self._record_attempt(cam, pattern, features is None, now)
                if features is not None:
                    scored(group.members, group.union_box(by_key), features, spec.stage)
        elif pattern == "weapon_near_hand":
            for group in gate.groups:
                if "weapon" not in group.reasons:
                    continue
                windows = self._windows(cam, group.members, spec.max_gap_s, ts)
                best = None
                for key, window in windows.items():
                    f = feat.weapon_near_hand(window, group.weapons)
                    if f is not None and (best is None or f["object_wrist_distance"] < best["object_wrist_distance"]):
                        best = f
                self._record_attempt(cam, pattern, best is None, now)
                if best is None:
                    continue
                if best["raised_arm"] >= 1.0 and len(group.members) >= 2 and group.reasons & {"proximity"}:
                    cam.weapon_corroborated_at = ts
                stage = STAGE_CRITICAL if ts - cam.weapon_corroborated_at <= WEAPON_CORROBORATION_S else spec.stage
                scored(group.members, group.union_box(by_key), best, stage)
        elif pattern == "person_down":
            for key in sorted(gate.down):
                if key not in by_key:
                    continue
                history = cam.kp.get(key)
                window = history.segment(spec.max_gap_s, WINDOW_S, now=ts) if history else []
                stillness = cam.stillness.get(key, (0.0, ts))[0]
                f = feat.person_down(cam.gate.boxes[key], window, ts=ts, stillness_s=stillness) if window else None
                self._record_attempt(cam, pattern, not window, now)
                if f is None:
                    continue
                scored((key,), by_key[key].box, f, spec.stage)
        elif pattern == "crowd_convergence":
            if gate.crowd is not None:
                persons = list(by_key.values())
                f = feat.crowd_divergence(persons, churn=self._churn_ratio(cam, len(persons)), motion_z=motion_z)
                if f is not None:
                    scored(gate.crowd.members, gate.crowd.union_box(by_key), f, spec.stage)
        elif pattern == "concealment_egress":
            for group in gate.groups:
                if "solo_kinematic" not in group.reasons:
                    continue
                windows = self._windows(
                    cam, group.members, spec.max_gap_s, ts, duration=SOLO_CONCEAL_WINDOW_S
                )
                if not windows:
                    self._record_attempt(cam, pattern, True, now)
                    continue
                for key, window in windows.items():
                    f = feat.concealment_egress_features(window, cam.gate.boxes.get(key))
                    self._record_attempt(cam, pattern, f is None, now)
                    if f is not None:
                        scored((key,), by_key[key].box, f, spec.stage)
        elif pattern == "evasive_shielding":
            for group in gate.groups:
                if "solo_kinematic" not in group.reasons:
                    continue
                windows = self._windows(
                    cam, group.members, spec.max_gap_s, ts, duration=SOLO_EVASIVE_WINDOW_S
                )
                if not windows:
                    self._record_attempt(cam, pattern, True, now)
                    continue
                for key, window in windows.items():
                    f = feat.evasive_shielding_features(window, cam.gate.boxes.get(key), baseline=0.0)
                    self._record_attempt(cam, pattern, f is None, now)
                    if f is not None:
                        scored((key,), by_key[key].box, f, spec.stage)
        elif pattern == "tailgating_bypass":
            tg_zones = [z for z in settings.zones if z.kind in _TAILGATE_ZONE_KINDS]
            if tg_zones:
                for group in gate.groups:
                    if len(group.members) < 2 or not group.reasons & {"proximity", "approach"}:
                        continue
                    windows = self._windows(
                        cam, group.members, spec.max_gap_s, ts, duration=TAILGATE_WINDOW_S
                    )
                    if len(windows) < 2:
                        self._record_attempt(cam, pattern, True, now)
                        continue
                    best = None
                    for a, b in feat._pairs(sorted(windows)):
                        pairs = feat._align(windows[a], windows[b])
                        if len(pairs) < 2:
                            continue
                        f = feat.tailgating_features(pairs, tg_zones, frame_w=width, frame_h=height)
                        if f is not None and (best is None or f["follow_distance"] < best["follow_distance"]):
                            best = f
                    if best is not None:
                        self._record_attempt(cam, pattern, False, now)
                        scored(group.members, group.union_box(by_key), best, spec.stage)
        elif pattern == "extended_dwell":
            results.extend(self._dwell(cam, settings, by_key, ts, width, height, calibration, trace))
        return results

    def _dwell(self, cam, settings, by_key, ts, width, height, calibration, trace):
        spec = PATTERNS["extended_dwell"]
        prior = spec.priors["dwell_s"]
        zones = [z for z in settings.zones if z.kind == "dwell" and len(z.polygon) >= 3]
        out = []
        seen: set[tuple[int, int]] = set()
        for zone in zones:
            limit = float(zone.dwell_s or prior.mean)
            logit_t = math.log(spec.base_threshold / (1 - spec.base_threshold))
            mean = limit - prior.std * (logit_t - spec.bias) / prior.weight
            for key, p in by_key.items():
                fx = (p.box[0] + p.box[2]) / 2.0 / max(width, 1)
                fy = p.box[3] / max(height, 1)
                if not point_in_polygon(fx, fy, [list(pt) for pt in zone.polygon]):
                    continue
                since, _last = cam.dwell.get((key, zone.zone_id), (ts, ts))
                cam.dwell[(key, zone.zone_id)] = (since, ts)
                seen.add((key, zone.zone_id))
                features = {"dwell_s": ts - since}
                if self._excluded(settings, "extended_dwell", p.box, width, height):
                    continue
                result = score_pattern("extended_dwell", features, sensitivity=settings.sensitivity,
                                       calibration=calibration, mean_override={"dwell_s": mean})
                out.append((frozenset({key, -int(zone.zone_id) - 1}), p.box, result, spec.stage))
        for k in [k for k, (_s, last) in cam.dwell.items() if k not in seen and ts - last > DWELL_GRACE_S]:
            del cam.dwell[k]
        return out

    def _fire(
        self,
        camera_id,
        settings,
        result: ScoreResult,
        stage,
        union,
        group_size,
        ts,
        seq,
        width,
        height,
        cam,
        trace,
        escalation,
        decision: FireDecision | None = None,
        *,
        window_features: list[dict[str, float]] | None = None,
        group_key: frozenset[int] | None = None,
        chain_stages: list[str] | None = None,
        compound_confidence: float | None = None,
    ) -> dict | None:
        from sentinel.utils.envelope import new_msg_id  # noqa: PLC0415

        if chain_stages is None:
            subject_keys = [k for k in group_key if k >= 0] if group_key is not None else None
            chain_match = self.chain_tracker.observe(
                camera_id,
                result.pattern,
                float(result.score),
                float(ts),
                subject_keys=subject_keys,
            )
            if chain_match is not None:
                chain_stages = list(chain_match.chain_stages)
                compound_confidence = chain_match.compound_confidence

        spec = PATTERNS[result.pattern]
        fps = cam.effective_fps if spec.keypoint_based else cam.inference_fps
        try:
            payload = messages.PatternEventPayload(
                msg_id=new_msg_id(),
                camera_id=camera_id,
                pattern=result.pattern,
                stage=stage,
                score=round(min(1.0, max(0.0, result.score)), 4),
                threshold=round(result.threshold, 4),
                calibrated=result.calibrated,
                shadow=settings.shadow,
                signals=[{"name": s.name, "level": s.level} for s in result.signals],
                features={k: round(v, 4) for k, v in result.features.items()},
                group_size=max(1, min(500, int(group_size))),
                effective_fps=round(min(120.0, max(0.0, fps)), 2),
                model=MODEL_ID,
                scorer_version=SCORER_VERSION,
                capture_ts=float(ts),
                seq=max(0, int(seq)),
                dedupe_cell=dedupe_cell(union, width, height),
                e_value=(
                    round(max(0.0, float(decision.e_value)), 6)
                    if decision is not None
                    else None
                ),
                conformal_p=(
                    round(min(1.0, max(0.0, float(decision.conformal_p))), 6)
                    if decision is not None
                    else None
                ),
                epistemic_sd=(
                    round(max(0.0, float(decision.epistemic_sd)), 6)
                    if decision is not None
                    else None
                ),
                window_features=window_features,
                chain_stages=chain_stages,
                compound_confidence=(
                    round(min(1.0, max(0.0, float(compound_confidence))), 4)
                    if compound_confidence is not None
                    else None
                ),
            ).model_dump(exclude_none=True)
        except Exception:
            logger.exception("Could not build pattern event payload")
            return None
        self.publisher.publish(messages.TYPE_EVENT, camera_id, payload)
        self.events_total += 1
        self._event_times.append(self._clock())
        self.baseline.exclude(camera_id)
        signals = ", ".join(f"{SIGNAL_LABELS.get(s.name, s.name)} ({s.level})" for s in result.signals)
        notes = []
        if not result.calibrated:
            notes.append("uncalibrated")
        if settings.shadow:
            notes.append("shadow mode: logged, no alert")
        if escalation:
            notes.append("escalation")
        if stage == STAGE_INFO:
            notes.append("timeline only")
        risk_note = ""
        if decision is not None and decision.threshold_log_e > 0.0:
            risk_note = (
                f" · log_e={decision.log_e:.2f}/{decision.threshold_log_e:.2f}"
                f" conf_p={decision.conformal_p:.3f} epi_sd={decision.epistemic_sd:.2f}"
            )
        sg = self._stgcn_summary(self._fresh_stgcn_forecast(cam, float(ts)))
        stgcn_note = (
            f" · stgcn={sg['top_precursor']} ttc={sg['ttc_s']:.2f}s conf={sg['conf']:.2f}"
            if sg is not None
            else ""
        )
        chain_note = (
            f" · chain={' -> '.join(chain_stages)} compound={float(compound_confidence):.2f}"
            if chain_stages and compound_confidence is not None
            else ""
        )
        if trace is not None:
            trace_extra: dict[str, Any] = {}
            if sg is not None:
                trace_extra.update(
                    {
                        "stgcn_precursor": sg["top_precursor"],
                        "stgcn_ttc_s": sg["ttc_s"],
                        "stgcn_conf": sg["conf"],
                    }
                )
            if chain_stages and compound_confidence is not None:
                trace_extra["chain_stages"] = list(chain_stages)
                trace_extra["compound_confidence"] = round(float(compound_confidence), 4)
            trace.emit(
                "pattern",
                f"pattern: EVENT {spec.label} → {stage.replace('_', ' ')} stage · score {result.score:.2f} "
                f"vs threshold {result.threshold:.2f} ({'; '.join(notes)}){risk_note}{stgcn_note}{chain_note}"
                f" · signals: {signals}",
                pattern=result.pattern, stage=stage, score=round(result.score, 3),
                threshold=round(result.threshold, 3), shadow=settings.shadow, event=payload["msg_id"],
                log_e=round(decision.log_e, 3) if decision else 0.0,
                conf_p=round(decision.conformal_p, 4) if decision else 1.0,
                epi_sd=round(decision.epistemic_sd, 3) if decision else 0.0,
                **trace_extra,
            )
        return payload

    # ── trace ───────────────────────────────────────────────────────────

    def _trace_gate(self, cam: _CamState, trace, gate: GateResult, settings) -> None:
        if gate.open == cam.gate_open:
            return
        cam.gate_open = gate.open
        if gate.open:
            parts = []
            for group in gate.groups:
                reasons = sorted(group.reasons)
                labels = {
                    "proximity": "close together",
                    "approach": "closing fast",
                    "weapon": "knife-like object",
                    "down": "possible fall",
                    "solo_kinematic": "unusual movement or zone activity",
                }
                parts.append(f"{len(group.members)} people ({', '.join(labels.get(r, r) for r in reasons)})"
                             if len(group.members) > 1 else
                             f"1 person ({', '.join(labels.get(r, r) for r in reasons)})")
            if gate.crowd is not None:
                parts.append(f"crowd of {len(gate.crowd.members)}")
            trace.emit("pattern", "pattern: interaction gate open · " + "; ".join(parts), gate=True)
        else:
            trace.emit("pattern", "pattern: interaction gate closed", gate=False)

    def _trace_burst(self, cam: _CamState, trace, decision, wanted: bool, now: float) -> None:
        if decision.in_burst and not cam.in_burst:
            cam.burst_since = now
            trace.emit(
                "pattern",
                f"pattern: pose burst started · target {decision.target_fps:.1f} fps "
                f"(budget {self.config.pose_budget_per_s:.0f} crops/s)",
                burst=True, fps=round(decision.target_fps, 1),
            )
        elif not decision.in_burst and cam.in_burst:
            cam.burst_since = None
            trace.emit("pattern", "pattern: pose burst ended", burst=False)
        if decision.preempted is not None:
            trace.emit("pattern", "pattern: pose burst slot taken from a lower-priority camera "
                       "(order: person down, multi-person / knife-like, contact, approach)")
        if wanted and not decision.in_burst and decision.reason:
            trace.emit_throttled(f"pattern-noburst:{decision.reason}", 15.0, "pattern",
                                 f"pattern: pose burst not started: {_REASON_TEXT.get(decision.reason, decision.reason)}",
                                 reason=decision.reason)
        cam.in_burst = decision.in_burst

    def _trace_crossing(
        self,
        cam: _CamState,
        trace,
        pattern: str,
        result: ScoreResult,
        group,
        decision: FireDecision | None = None,
        risk_ms: float = 0.0,
        *,
        ts: float | None = None,
    ) -> None:
        over = result.over
        if over and not cam.over.get(pattern) and trace is not None:
            risk_str = ""
            if decision is not None and decision.threshold_log_e > 0.0:
                risk_str = (
                    f" · log_e={decision.log_e:.2f}/{decision.threshold_log_e:.2f}"
                    f" conf_p={decision.conformal_p:.3f} epi_sd={decision.epistemic_sd:.2f}"
                    f" · {risk_ms:.2f} ms"
                )
            fresh_fc = self._fresh_stgcn_forecast(cam, ts) if ts is not None else cam.last_stgcn_forecast
            sg = self._stgcn_summary(fresh_fc)
            stgcn_str = (
                f" · stgcn={sg['top_precursor']} ttc={sg['ttc_s']:.2f}s conf={sg['conf']:.2f}"
                if sg is not None
                else ""
            )
            trace_extra: dict[str, Any] = {}
            if sg is not None:
                trace_extra = {
                    "stgcn_precursor": sg["top_precursor"],
                    "stgcn_ttc_s": sg["ttc_s"],
                    "stgcn_conf": sg["conf"],
                }
            trace.emit_throttled(
                f"pattern-cross:{pattern}", 2.0, "pattern",
                f"pattern: {PATTERNS[pattern].label} score {result.score:.2f} ≥ threshold "
                f"{result.threshold:.2f} ({'calibrated' if result.calibrated else 'uncalibrated'}){risk_str}{stgcn_str}",
                pattern=pattern, score=round(result.score, 3),
                log_e=round(decision.log_e, 3) if decision else 0.0,
                conf_p=round(decision.conformal_p, 4) if decision else 1.0,
                epi_sd=round(decision.epistemic_sd, 3) if decision else 0.0,
                **trace_extra,
            )
        cam.over[pattern] = over

    def _trace_inactive(self, cam: _CamState, trace, inactive: dict[str, str], settings) -> None:
        for pattern, reason in inactive.items():
            if cam.inactive.get(pattern) == reason:
                continue
            spec = PATTERNS[pattern]
            detail = _REASON_TEXT.get(reason, reason)
            if reason == "low_fps":
                fps = cam.effective_fps if spec.keypoint_based else cam.inference_fps
                detail = f"insufficient frame rate ({fps:.1f} fps, needs {spec.min_fps:g})"
            trace.emit("pattern", f"pattern: {spec.label} inactive: {detail}", pattern=pattern,
                       inactive=reason)
        for pattern in cam.inactive:
            if pattern not in inactive and settings.pattern_on(pattern):
                trace.emit_throttled(f"pattern-active:{pattern}", 10.0, "pattern",
                                     f"pattern: {PATTERNS[pattern].label} active again", pattern=pattern)

    # ── live layer ──────────────────────────────────────────────────────

    @staticmethod
    def _fresh_stgcn_forecast(cam: _CamState, ts: float) -> Any | None:
        fc = cam.last_stgcn_forecast
        if fc is None or cam.last_stgcn_ts == -math.inf:
            return None
        if ts - cam.last_stgcn_ts > STALE_STGCN_S or cam.last_stgcn_ts > ts + 1e-6:
            return None
        return fc

    @staticmethod
    def _stgcn_summary(forecast: Any | None) -> dict[str, Any] | None:
        if forecast is None:
            return None
        scores = getattr(forecast, "scores", None)
        if not isinstance(scores, dict) or not scores:
            return None
        confirmed = getattr(forecast, "confirmed_precursor", None)
        if isinstance(confirmed, str) and confirmed in PRECURSOR_CLASSES and confirmed in scores:
            top_name = confirmed
        else:
            valid_items = [
                (k, float(v))
                for k, v in scores.items()
                if k in PRECURSOR_CLASSES
                and not isinstance(v, bool)
                and isinstance(v, (int, float))
                and math.isfinite(float(v))
            ]
            if not valid_items:
                return None
            top_name = max(valid_items, key=lambda kv: kv[1])[0]
        raw_conf_val = scores.get(top_name)
        if isinstance(raw_conf_val, bool) or not isinstance(raw_conf_val, (int, float)):
            return None
        raw_conf = float(raw_conf_val)
        if not math.isfinite(raw_conf) or raw_conf <= 0.0:
            return None
        raw_ttc_val = getattr(forecast, "time_to_contact_s", 0.0)
        if isinstance(raw_ttc_val, bool) or not isinstance(raw_ttc_val, (int, float)):
            raw_ttc = 0.0
        else:
            raw_ttc = float(raw_ttc_val)
            if not math.isfinite(raw_ttc):
                raw_ttc = 0.0
        return {
            "top_precursor": top_name,
            "ttc_s": round(max(0.0, min(10.0, raw_ttc)), 2),
            "conf": round(max(0.0, min(1.0, raw_conf)), 3),
        }

    def _pt(self, cam: _CamState, settings, gate: GateResult | None, by_key, ts: float) -> dict | None:
        pt: dict[str, Any] = {}
        skeletons = []
        if gate is not None:
            order: list[int] = []
            for group in sorted(gate.groups, key=lambda g: -len(g.members)):
                order.extend(k for k in group.members if k not in order)
            order.extend(k for k in by_key if k not in order)
            for key in order:
                pose = cam.last_pose.get(key)
                if pose is None or ts - pose[0] > STALE_RESULT_S or pose[0] > ts + 1e-6:
                    continue
                _pts, kps, conf, box = pose
                skeletons.append(skeleton_entry(box, kps, conf))
                if len(skeletons) >= MAX_SKELETONS:
                    break
        pt["sk"] = skeletons
        ew = threshold_for(PATTERNS["rapid_approach"], settings.sensitivity)
        scores = [s for s in cam.frame_scores if s[4] != STAGE_INFO]
        if gate is not None and gate.open and scores:
            risk = max(s[2] for s in scores)
            if risk >= ew:
                groups = []
                stage_rank = -1
                stage = "none"
                for union, pattern, score, threshold, s_stage in sorted(scores, key=lambda s: -s[2]):
                    if score < ew:
                        continue
                    level = "high" if score >= threshold else "medium" if score >= (ew + threshold) / 2 else "low"
                    groups.append({"b": [int(round(v)) for v in union], "pattern": pattern, "level": level})
                    if score >= threshold and STAGE_RANK[s_stage] > stage_rank:
                        stage_rank, stage = STAGE_RANK[s_stage], s_stage
                if stage == "none":
                    stage = STAGE_EARLY_WARNING
                pt["risk"] = round(float(min(1.0, risk)), 2)
                pt["stage"] = stage
                pt["groups"] = groups[:8]
                pt["rk"] = {
                    "er": round(float(min(1.0, max(0.0, cam.last_e_ratio))), 2),
                    "cp": round(float(min(1.0, max(0.0, cam.last_conformal_p))), 3),
                    "es": round(float(min(9.99, max(0.0, cam.last_epistemic_sd))), 2),
                }
        if not self.stgcn_shadow_mode:
            fresh_stgcn = self._fresh_stgcn_forecast(cam, ts)
            sg = self._stgcn_summary(fresh_stgcn)
            if sg is not None and (
                "risk" in pt
                or (gate is not None and gate.open)
                or getattr(fresh_stgcn, "confirmed_precursor", None) is not None
            ):
                pt["sg"] = sg
        pt["inactive"] = sorted(p for p in cam.inactive if settings.pattern_on(p))
        if settings.shadow:
            pt["sh"] = True
        if not pt["sk"] and "risk" not in pt and "sg" not in pt and not pt["inactive"]:
            return None
        return pt

    # ── clips ───────────────────────────────────────────────────────────

    def publish_clip(self, camera_id: int, event_msg_id: str, path: str, sha256: str,
                     duration_s: float | None) -> bool:
        from sentinel.utils.envelope import new_msg_id  # noqa: PLC0415

        try:
            payload = messages.PatternClipPayload(
                msg_id=new_msg_id(), event_msg_id=event_msg_id, camera_id=camera_id, path=path[:500],
                sha256=sha256, duration_s=None if duration_s is None else max(0.0, min(3600.0, duration_s)),
            ).model_dump()
        except Exception:
            logger.exception("Could not build pattern clip payload")
            return False
        return self.publisher.publish(messages.TYPE_CLIP, camera_id, payload)

    # ── status / metrics ────────────────────────────────────────────────

    def metrics(self) -> dict[str, float | int]:
        now = self._clock()
        while self._event_times and now - self._event_times[0] > 60.0:
            self._event_times.popleft()
        out: dict[str, float | int] = {
            "pose_ms_p50": 0.0, "pose_ms_p95": 0.0, "crops_posed_per_s": 0.0, "crops_posed_total": 0,
            "crops_dropped_budget": self.scheduler.dropped_budget,
            "crops_dropped_queue": 0, "crops_dropped_thermal": self.scheduler.dropped_thermal,
            "crops_dropped_error": 0, "crops_dropped_stale": 0,
            "cameras_in_burst": len(self.scheduler.active_cameras()),
            "inactive_low_fps_count": sum(len(c.inactive) for c in self._cams.values()),
            "events_per_min": len(self._event_times), "events_total": self.events_total,
            "suppressed_cooldown": sum(c.events.suppressed_cooldown for c in self._cams.values() if c.events),
            "suppressed_shadow_cap": sum(c.events.suppressed_shadow_cap for c in self._cams.values() if c.events),
            "loop_p95_ms": round(self.scheduler.loop_p95_ms, 1),
            "publish_errors": self.publisher.publish_errors,
            "spool_lines": self.publisher.spool_lines(),
            "spool_overflow": self.publisher.spool_overflow,
            "spool_dropped_stale": self.publisher.spool_dropped_stale,
            "stream_len": -1 if self._stream_len is None else self._stream_len,
            "burst_preemptions": self.scheduler.preemptions,
        }
        if self.worker is not None:
            counters = self.worker.counters
            if counters.pose_ms:
                values = np.array(counters.pose_ms)
                out["pose_ms_p50"] = round(float(np.percentile(values, 50)), 2)
                out["pose_ms_p95"] = round(float(np.percentile(values, 95)), 2)
            recent = [t for t in counters.posed_at if now - t <= 10.0]
            out["crops_posed_per_s"] = round(len(recent) / 10.0, 2)
            out["crops_posed_total"] = counters.crops_posed
            out["crops_dropped_queue"] = counters.dropped["queue"]
            out["crops_dropped_error"] = counters.dropped["error"]
            out["crops_dropped_stale"] = counters.dropped["stale"]
        return out

    @staticmethod
    def _stgcn_backend_label(forecaster: Any | None) -> str | None:
        if forecaster is None:
            return None
        backend = str(getattr(forecaster, "backend", "") or "").strip().lower()
        device = str(getattr(forecaster, "device", "") or "").strip().lower()
        is_cuda = device.startswith("cuda")
        if backend == "onnx":
            return "onnxruntime_cuda" if is_cuda else "onnxruntime_cpu"
        if backend == "pytorch":
            return "pytorch_cuda" if is_cuda else "pytorch_cpu"
        return backend or None

    def _stgcn_status(self) -> dict[str, Any]:
        forecaster = self.stgcn_forecaster
        active = forecaster is not None and not bool(getattr(forecaster, "_closed", False))
        manifest = getattr(forecaster, "manifest", None) if active else None
        eval_metrics = (
            dict(manifest.eval_metrics)
            if manifest is not None and isinstance(getattr(manifest, "eval_metrics", None), dict)
            else {}
        )
        return {
            "active": active,
            "shadow_mode": bool(self.stgcn_shadow_mode),
            "backend": self._stgcn_backend_label(forecaster) if active else None,
            "model_name": getattr(manifest, "name", None) if manifest is not None else None,
            "sha256": getattr(manifest, "sha256", None) if manifest is not None else None,
            "provenance": getattr(manifest, "provenance", None) if manifest is not None else None,
            "dataset_version": (getattr(manifest, "dataset_version", "") or None) if manifest is not None else None,
            "dataset_kind": getattr(manifest, "dataset_kind", None) if manifest is not None else None,
            "signature_verified": bool(getattr(forecaster, "signature_verified", False)) if active else False,
            "signer_fingerprint": getattr(manifest, "signer_fingerprint", None) if manifest is not None else None,
            "eval_metrics": eval_metrics,
            "solo_temperature": (
                float(manifest.solo_temperature)
                if manifest is not None and getattr(manifest, "solo_temperature", None) is not None
                else None
            ),
            "pair_temperature": (
                float(manifest.pair_temperature)
                if manifest is not None and getattr(manifest, "pair_temperature", None) is not None
                else None
            ),
            "inactive_reason": None if active else (self._stgcn_inactive_reason or "not_provisioned"),
            "shadow_forecasts_total": int(self._stgcn_shadow_forecasts),
            "shadow_confirmed_total": int(self._stgcn_shadow_confirmed),
        }

    def status(self) -> dict[str, Any]:
        engine = getattr(self.worker, "engine", None)
        breaker = self.worker.breaker.snapshot() if self.worker is not None else {
            "state": "closed", "backoff_s": 30.0, "retry_in_s": None, "opened": 0}
        cameras: dict[str, Any] = {}
        for camera_id, settings in sorted(self._settings.items()):
            cam = self._cams.get(camera_id)
            on = settings.enabled and any(settings.pattern_on(k) for k in PATTERNS)
            in_burst = self.scheduler.in_burst(camera_id)
            state = "off" if not on else "burst" if in_burst else "gate_open" if cam and cam.gate_open else "idle"
            cameras[str(camera_id)] = {
                "state": state,
                "in_burst": in_burst,
                "gate_open": bool(cam and cam.gate_open),
                "effective_fps": round(cam.effective_fps, 2) if cam else 0.0,
                "inference_fps": round(cam.inference_fps, 2) if cam else 0.0,
                "shadow": settings.shadow,
                "inactive": dict(cam.inactive) if cam and on else {},
                "disabled": dict(settings.disabled_reasons),
            }
        return {
            "v": 1,
            "updated_at": self._wall(),
            "enabled": self.enabled,
            "running": self.available,
            "reason": redact(self.reason),
            "provider": getattr(engine, "provider", None) if self.available else None,
            "model": MODEL_ID,
            "model_sha256": POSE_MODEL.sha256,
            "provenance": POSE_MODEL.provenance,
            "scorer_version": SCORER_VERSION,
            "breaker": breaker,
            "last_error": redact(self.worker.breaker.last_error) if self.worker is not None else None,
            "throttle": self._throttle,
            "shed": self.scheduler.shed,
            "stgcn": self._stgcn_status(),
            "drift_summary": self.drift_monitor.summary(),
            "cameras": cameras,
            "metrics": self.metrics(),
        }

    def publish_status(self, redis_client) -> None:
        """Best-effort status + metrics + spool drain (expires if inference dies)."""
        with self._lock:
            try:
                self._stream_len = int(redis_client.xlen(messages.STREAM))
            except Exception:
                self._stream_len = None
            try:
                self.publisher.drain()
            except Exception:
                logger.debug("Pattern spool drain failed", exc_info=True)
            status = self.status()
            try:
                redis_client.set(STATUS_KEY, json.dumps(status, separators=(",", ":")), ex=STATUS_TTL_S)
                redis_client.hset(METRICS_KEY, mapping={k: str(v) for k, v in status["metrics"].items()})
                redis_client.expire(METRICS_KEY, METRICS_TTL_S)
            except Exception:
                logger.debug("Could not publish pattern stage status", exc_info=True)
            self.baseline.maybe_flush()


def skeleton_entry(box, keypoints: np.ndarray, conf: np.ndarray) -> dict:
    """``{"b": [x1,y1,x2,y2], "k": [[x,y,c]×17]}`` ints; c = clip(conf, 0, 1) quantized 0–9 (F11)."""
    k = []
    for (x, y), c in zip(np.asarray(keypoints), np.asarray(conf)):
        level = int(round(min(1.0, max(0.0, float(c))) * 9))
        if not (math.isfinite(float(x)) and math.isfinite(float(y))) or float(c) < 0.3:
            k.append([0, 0, 0])
        else:
            k.append([int(round(float(x))), int(round(float(y))), level])
    return {"b": [int(round(float(v))) for v in box], "k": k}


__all__ = [
    "INACTIVE_REASONS",
    "METRICS_KEY",
    "RISK_CAMERA_KEY_PREFIX",
    "RISK_CAMERA_TTL_S",
    "STATUS_KEY",
    "Group",
    "PatternFrame",
    "PatternPublisher",
    "PatternStage",
    "dedupe_cell",
    "redact",
    "risk_camera_key",
    "skeleton_entry",
]
