"""Continuous-time anytime-valid log-supermartingale e-process and ORT-CUDA E-Net session.

Mathematical formulation (Blueprint §5.2.2):
- Inter-frame elapsed time ``dt_s = clip(t_s - t_{s-1}, 0.01, max_gap_s)`` normalized
  by reference cadence ``tau_0 = 0.10 s``.
- Predictable (``F_{s-1}``-measurable) betting fraction ``lambda_s in [0, 0.85]`` with
  step e-value:
    ``e_s = max(e_floor, 1 + lambda_s * ((p_hat_s - p_0) / (p_0 * (1 - p_0))) * min(1, dt_s / tau_0))``
  satisfying ``E_{H0}[e_s | F_{s-1}] <= 1`` for any variable frame rate or VoI scheduler.
- Reflected CUSUM-martingale log-wealth accumulation:
    ``l_t = max(0.0, l_{t-1} + log(e_t))``, firing iff ``l_t >= log(1 / alpha_t)``.
- Optional ORT-CUDA ``ENetSession`` (``enet_fp16.onnx``, ``12 MB`` static arena,
  ``session.disable_cpu_ep_fallback = "1"``, fixed batch buckets ``(1, 2, 4, 8, 16)``)
  whose bounded log-density-ratio residual ``delta_enet(z_{t-7:t})`` is tilt-centered
  via log-MGF normalization so ``E_{H0}[e_s | F_{s-1}] <= 1`` remains invariant.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from sentinel.inference.gpu import GPUUnavailableError, require_gpu
from sentinel.patterns.catalog import PATTERNS, Prior
from sentinel.risk.conformal import ALPHA_MAX, ALPHA_MIN, Z_CLIP, validate_allowlisted_features
from sentinel.risk.manifest import (
    ENET_BUCKETS,
    ENET_DEFAULT_DELTA_BOUND,
    ENET_FEATURES,
    ENET_GPU_MEM_LIMIT_BYTES,
    ENET_PATTERNS,
    ENET_WINDOW_T,
    ENetManifest,
    verify_enet_model,
)

CUDA_PROVIDER = "CUDAExecutionProvider"

# Build canonical global prior table across all 25 allowlisted features for (T=8, D=25) E-Net windows.
_GLOBAL_FEATURE_PRIORS: dict[str, Prior] = {}
for _spec in PATTERNS.values():
    for _fname, _prior in _spec.priors.items():
        if _fname not in _GLOBAL_FEATURE_PRIORS:
            _GLOBAL_FEATURE_PRIORS[_fname] = _prior
for _fname in ENET_FEATURES:
    if _fname not in _GLOBAL_FEATURE_PRIORS:
        _GLOBAL_FEATURE_PRIORS[_fname] = Prior(weight=0.0, mean=0.0, std=1.0)


def bucket_for_batch(n: int) -> int:
    """Smallest fixed CUDA bucket in ``(1, 2, 4, 8, 16)`` >= ``n`` (capped at 16)."""
    if n <= 0:
        raise ValueError("batch size must be >= 1")
    for b in ENET_BUCKETS:
        if n <= b:
            return b
    return ENET_BUCKETS[-1]


def standardize_allowlist_window(
    frames: Sequence[Mapping[str, Any]],
    *,
    window_t: int = ENET_WINDOW_T,
) -> np.ndarray:
    """Convert ``1..T`` allowlisted feature dicts into ``(T=8, D=25)`` FP16 tensor.

    Raises ``ValueError`` if any frame contains a key outside ``FEATURE_ALLOWLIST``.
    Missing features in a frame default to their catalog prior mean (standardized 0.0).
    Shorter causal prefixes are left-padded with the earliest available frame.
    """
    if not frames:
        raise ValueError("at least one feature frame is required")
    cleaned = [validate_allowlisted_features(f) for f in frames[-window_t:]]
    while len(cleaned) < window_t:
        cleaned.insert(0, cleaned[0])

    arr = np.zeros((window_t, len(ENET_FEATURES)), dtype=np.float32)
    for t_idx, fmap in enumerate(cleaned):
        for d_idx, fname in enumerate(ENET_FEATURES):
            if fname not in fmap:
                arr[t_idx, d_idx] = 0.0
            else:
                prior = _GLOBAL_FEATURE_PRIORS[fname]
                std = prior.std if prior.std else 1.0
                z = (fmap[fname] - prior.mean) / std
                arr[t_idx, d_idx] = min(Z_CLIP, max(-Z_CLIP, z))
    return arr.astype(np.float16)


def tilt_center_log_mgf(
    raw_delta: np.ndarray | float,
    *,
    manifest_log_z: float = 0.0,
    null_residuals: Sequence[float] | np.ndarray | None = None,
    delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
) -> np.ndarray:
    """Tilt-center bounded log-density-ratio residuals so ``E_{H0}[exp(delta - psi)] <= 1``.

    Combines the manifest's held-out ``null_mgf_log_z`` with an Empirical-Bernstein
    finite-sample upper confidence bound over bounded ``exp(r) in [e^-B, e^B]``.
    """
    clipped = np.clip(np.asarray(raw_delta, dtype=np.float64), -delta_bound, delta_bound)
    psi = float(manifest_log_z)
    if null_residuals is not None:
        r_arr = np.asarray(null_residuals, dtype=np.float64)
        if r_arr.size > 0:
            r_clip = np.clip(r_arr, -delta_bound, delta_bound)
            exp_r = np.exp(r_clip)
            n_r = float(exp_r.size)
            mean_e = float(np.mean(exp_r))
            var_e = float(np.var(exp_r, ddof=1)) if exp_r.size > 1 else (math.exp(delta_bound) ** 2)
            span = math.exp(delta_bound) - math.exp(-delta_bound)
            log_inv_delta = math.log(100.0)  # 99% upper MGF concentration safety margin
            ucb_z = (
                mean_e
                + math.sqrt(2.0 * var_e * log_inv_delta / n_r)
                + (3.0 * span * log_inv_delta) / n_r
            )
            psi = max(psi, math.log(max(ucb_z, 1e-12)))
    else:
        psi = max(psi, 0.0)
    return np.exp(clipped - psi)


#: Canonical mapping from each Early Warning pattern to corroborating ST-GCN precursor classes.
PATTERN_TO_STGCN_PRECURSORS: dict[str, tuple[str, ...]] = {
    "contact_impulse": ("rapid_arm_raise",),
    "multi_person_rapid_movement": ("rapid_arm_raise", "approach_surge"),
    "person_down": ("postural_collapse",),
    "concealment_egress": ("concealment_tuck", "grab_and_egress"),
    "evasive_shielding": ("evasive_loiter",),
    "rapid_approach": ("approach_surge",),
    "crowd_convergence": ("crowd_compression",),
    "tailgating_bypass": ("tandem_tailgate",),
    "weapon_near_hand": ("rapid_arm_raise",),
    "extended_dwell": (),
}

STGCN_MIN_NULL_CALIBRATION_SAMPLES = 16


def stgcn_pattern_tilted_evalue(
    pattern: str,
    forecast: Any | None,
    *,
    null_residuals: Sequence[float] | np.ndarray | None = None,
    manifest_log_z: float | None = None,
    delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
    min_null_samples: int = STGCN_MIN_NULL_CALIBRATION_SAMPLES,
) -> tuple[float | None, float | None]:
    """Compute an epistemic-attenuated, strictly tilt-centered ST-GCN step e-value.

    Returns ``(tilted_e, raw_delta)`` where ``tilted_e`` satisfies ``E_{H0}[tilted_e | F_{s-1}] <= 1``
    via :func:`tilt_center_log_mgf`. During cold start (when neither ``manifest_log_z`` nor
    ``min_null_samples`` prior ``F_{s-1}`` null residuals are available), ``psi = delta_bound``
    is applied so ``tilted_e <= 1.0`` deterministically and can never inflate false alerts under ``H0``.
    """
    if forecast is None:
        return None, None
    precursors = PATTERN_TO_STGCN_PRECURSORS.get(pattern, ())
    if not precursors:
        return None, None
    scores = getattr(forecast, "scores", None)
    if not isinstance(scores, Mapping) or not scores:
        return None, None

    matched = [
        float(scores[c])
        for c in precursors
        if c in scores
        and not isinstance(scores[c], bool)
        and isinstance(scores[c], (int, float))
        and math.isfinite(float(scores[c]))
    ]
    if not matched:
        return None, None

    p_sg = min(1.0 - 1e-4, max(1e-4, max(matched)))
    logit_sg = math.log(p_sg / (1.0 - p_sg))
    epi_raw = getattr(forecast, "epistemic_sd", 0.0)
    if isinstance(epi_raw, bool) or not isinstance(epi_raw, (int, float)) or not math.isfinite(float(epi_raw)):
        return None, None
    epi_sd = max(0.0, float(epi_raw))
    atten = 1.0 / math.sqrt(1.0 + (math.pi / 8.0) * (epi_sd ** 2))
    bound = max(0.1, float(delta_bound))
    raw_delta = max(-bound, min(bound, logit_sg * atten))

    has_null_cal = null_residuals is not None and len(null_residuals) >= max(1, int(min_null_samples))
    if manifest_log_z is not None and math.isfinite(float(manifest_log_z)):
        tilted = tilt_center_log_mgf(
            raw_delta,
            manifest_log_z=float(manifest_log_z),
            null_residuals=null_residuals if has_null_cal else None,
            delta_bound=bound,
        )
    elif has_null_cal:
        tilted = tilt_center_log_mgf(
            raw_delta,
            manifest_log_z=0.0,
            null_residuals=null_residuals,
            delta_bound=bound,
        )
    else:
        # Cold-start fail-safe: psi = delta_bound guarantees exp(raw_delta - psi) <= 1.0 under H0.
        tilted = tilt_center_log_mgf(
            raw_delta,
            manifest_log_z=bound,
            null_residuals=None,
            delta_bound=bound,
        )
    return float(np.asarray(tilted, dtype=np.float64).item()), float(raw_delta)


@dataclass(frozen=True)
class EProcessConfig:
    alpha_target: float = 0.05
    tau_0: float = 0.10
    lambda_max: float = 0.85
    e_floor: float = 0.05
    p0_default: float = 0.16
    enet_mix_weight: float = 0.30
    stgcn_mix_weight: float = 0.15

    def __post_init__(self) -> None:
        if not (ALPHA_MIN <= self.alpha_target <= ALPHA_MAX):
            raise ValueError(f"alpha_target must be in [{ALPHA_MIN}, {ALPHA_MAX}]")
        if self.tau_0 <= 0.0:
            raise ValueError("tau_0 must be positive")
        if not (0.0 < self.lambda_max <= 0.85):
            raise ValueError("lambda_max must be in (0, 0.85]")
        if not (0.0 < self.e_floor < 1.0):
            raise ValueError("e_floor must be in (0, 1)")
        if not (0.01 <= self.p0_default <= 0.90):
            raise ValueError("p0_default must be in [0.01, 0.90]")
        if not (0.0 <= self.enet_mix_weight <= 1.0):
            raise ValueError("enet_mix_weight must be in [0, 1]")
        if not (0.0 <= self.stgcn_mix_weight <= 1.0):
            raise ValueError("stgcn_mix_weight must be in [0, 1]")
        if self.enet_mix_weight + self.stgcn_mix_weight > 0.85:
            raise ValueError("enet_mix_weight + stgcn_mix_weight must be <= 0.85")


@dataclass
class _MartingaleState:
    log_wealth: float = 0.0
    prev_pos_g: float = 0.0
    excursions: float = 0.0
    last_ts: float | None = None
    history: deque[dict[str, float]] = field(default_factory=lambda: deque(maxlen=ENET_WINDOW_T))


@dataclass(frozen=True)
class EProcessStep:
    e_value: float
    step_e_value: float
    log_e: float
    threshold_log_e: float
    e_ratio: float
    lambda_s: float
    dt_s: float
    p_hat: float
    p0: float
    alpha_t: float
    fired: bool


def predictable_betting_fraction(
    *,
    prev_log_wealth: float,
    prev_pos_g: float,
    excursions: float,
    p0: float,
    cadence: float,
    lambda_max: float = 0.85,
    e_floor: float = 0.05,
) -> float:
    """Strictly ``F_{s-1}``-measurable Kelly/excursion-discounted betting fraction in ``[0, 0.85]``.

    Upper-bounded by ``(1 - e_floor) * (1 - p0) / cadence`` so ``1 + lambda_s * g_s >= e_floor``
    holds identically for every ``p_hat_s in [0, 1]`` without convex truncation bias,
    preserving ``E_{H0}[e_s | F_{s-1}] <= 1``.
    """
    safe_max = min(float(lambda_max), (1.0 - float(e_floor)) * (1.0 - float(p0)) / max(float(cadence), 1e-6))
    disc = 1.0 / ((1.0 + 1.45 * float(excursions)) ** 1.20)
    if prev_log_wealth > 0.0 or prev_pos_g > 0.0:
        base = min(
            float(lambda_max),
            max(0.0, 0.45 + 0.45 * math.tanh(0.8 * float(prev_log_wealth) + 0.6 * float(prev_pos_g))),
        )
    else:
        base = 0.38
    return float(max(0.0, min(base * disc, safe_max)))


class ContinuousTimeEProcess:
    """Continuous-time reflected log-supermartingale sequential e-process."""

    def __init__(self, config: EProcessConfig | None = None) -> None:
        self.config = config or EProcessConfig()
        self._states: dict[Any, _MartingaleState] = {}

    def state_log_e(self, key: Any) -> float:
        st = self._states.get(key)
        return float(st.log_wealth) if st is not None else 0.0

    def max_log_e(self) -> float:
        if not self._states:
            return 0.0
        return float(max(st.log_wealth for st in self._states.values()))

    def reset_key(self, key: Any) -> None:
        st = self._states.get(key)
        if st is not None:
            st.log_wealth = 0.0
            st.prev_pos_g = 0.0

    def prune(self, live_keys: set[Any]) -> None:
        for k in [k for k in self._states if k not in live_keys]:
            del self._states[k]

    def push_features(self, key: Any, features: Mapping[str, Any]) -> tuple[dict[str, float], ...]:
        clean = validate_allowlisted_features(features)
        st = self._states.setdefault(key, _MartingaleState())
        st.history.append(clean)
        return tuple(st.history)

    def state_history(self, key: Any) -> list[dict[str, float]]:
        """Return a copy of the causal ``<= T`` feature history for ``key``."""
        st = self._states.get(key)
        if st is None:
            return []
        return [dict(item) for item in st.history]

    def observe(
        self,
        key: Any,
        p_hat: float,
        *,
        capture_ts: float,
        max_gap_s: float = 0.50,
        alpha_t: float | None = None,
        p0: float | None = None,
        enet_tilted_e: float | None = None,
        stgcn_tilted_e: float | None = None,
    ) -> EProcessStep:
        cfg = self.config
        p_val = min(1.0, max(0.0, float(p_hat)))
        p0_val = min(0.90, max(0.01, float(cfg.p0_default if p0 is None else p0)))
        alpha_val = min(ALPHA_MAX, max(ALPHA_MIN, float(cfg.alpha_target if alpha_t is None else alpha_t)))
        gap_cap = max(0.02, float(max_gap_s))

        st = self._states.setdefault(key, _MartingaleState())
        if st.last_ts is None:
            dt_s = min(gap_cap, max(0.01, cfg.tau_0))
        elif float(capture_ts) - st.last_ts > gap_cap:
            # Trajectory broke across a gap exceeding max_gap_s; start fresh causal segment.
            st.log_wealth = 0.0
            st.prev_pos_g = 0.0
            dt_s = min(gap_cap, max(0.01, cfg.tau_0))
        else:
            dt_s = min(gap_cap, max(0.01, float(capture_ts) - st.last_ts))

        cadence = min(1.0, dt_s / cfg.tau_0)
        lam = predictable_betting_fraction(
            prev_log_wealth=st.log_wealth,
            prev_pos_g=st.prev_pos_g,
            excursions=st.excursions,
            p0=p0_val,
            cadence=cadence,
            lambda_max=cfg.lambda_max,
            e_floor=cfg.e_floor,
        )

        g_s = ((p_val - p0_val) / (p0_val * (1.0 - p0_val))) * cadence
        e_lin = max(cfg.e_floor, 1.0 + lam * g_s)

        w_enet = (
            cfg.enet_mix_weight
            if (enet_tilted_e is not None and math.isfinite(float(enet_tilted_e)) and float(enet_tilted_e) > 0.0)
            else 0.0
        )
        w_stgcn = (
            cfg.stgcn_mix_weight
            if (stgcn_tilted_e is not None and math.isfinite(float(stgcn_tilted_e)) and float(stgcn_tilted_e) > 0.0)
            else 0.0
        )
        if w_enet > 0.0 or w_stgcn > 0.0:
            w_lin = max(0.0, 1.0 - w_enet - w_stgcn)
            e_mix = w_lin * e_lin
            if w_enet > 0.0:
                e_enet_safe = cfg.e_floor + (1.0 - cfg.e_floor) * float(enet_tilted_e)
                e_mix += w_enet * e_enet_safe
            if w_stgcn > 0.0:
                e_stgcn_safe = cfg.e_floor + (1.0 - cfg.e_floor) * float(stgcn_tilted_e)
                e_mix += w_stgcn * e_stgcn_safe
            e_step = max(cfg.e_floor, e_mix)
        else:
            e_step = e_lin

        prev_l = st.log_wealth
        raw_l = prev_l + math.log(e_step)
        if prev_l > 0.0 and raw_l <= 0.0:
            st.excursions += 1.0
        new_l = max(0.0, raw_l)

        st.log_wealth = new_l
        st.prev_pos_g = max(0.0, g_s)
        ts_val = float(capture_ts)
        st.last_ts = ts_val if st.last_ts is None else max(st.last_ts, ts_val)

        thresh_log_e = math.log(1.0 / alpha_val)
        e_ratio = min(1.0, max(0.0, new_l / max(thresh_log_e, 1e-9)))
        fired = bool(new_l >= thresh_log_e)
        return EProcessStep(
            e_value=math.exp(min(new_l, 60.0)),
            step_e_value=e_step,
            log_e=new_l,
            threshold_log_e=thresh_log_e,
            e_ratio=e_ratio,
            lambda_s=lam,
            dt_s=dt_s,
            p_hat=p_val,
            p0=p0_val,
            alpha_t=alpha_val,
            fired=fired,
        )


def simulate_eprocess_batch(
    p_hat_matrix: np.ndarray,
    dt_matrix: np.ndarray,
    *,
    p0: float = 0.16,
    alpha: float = 0.05,
    max_gap_s: float = 0.50,
    config: EProcessConfig | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized batch evaluation matching :meth:`ContinuousTimeEProcess.observe` identically.

    Args:
        p_hat_matrix: ``(N, T)`` probabilities in ``[0, 1]``.
        dt_matrix: ``(N, T)`` inter-frame intervals in seconds.

    Returns:
        ``(ever_fired, max_log_e)`` arrays of shape ``(N,)``.
    """
    cfg = config or EProcessConfig(alpha_target=alpha, p0_default=p0)
    p_mat = np.clip(np.asarray(p_hat_matrix, dtype=np.float64), 0.0, 1.0)
    dts = np.clip(np.asarray(dt_matrix, dtype=np.float64), 0.01, max(0.02, float(max_gap_s)))
    if p_mat.shape != dts.shape or p_mat.ndim != 2:
        raise ValueError("p_hat_matrix and dt_matrix must have matching 2D shapes (N, T)")

    n_traj, n_steps = p_mat.shape
    p0_val = min(0.90, max(0.01, float(p0)))
    alpha_val = min(ALPHA_MAX, max(ALPHA_MIN, float(alpha)))
    thresh = math.log(1.0 / alpha_val)
    cadences = np.minimum(1.0, dts / cfg.tau_0)

    l_vec = np.zeros(n_traj, dtype=np.float64)
    prev_pos = np.zeros(n_traj, dtype=np.float64)
    excursions = np.zeros(n_traj, dtype=np.float64)
    max_l = np.zeros(n_traj, dtype=np.float64)
    ever_fired = np.zeros(n_traj, dtype=bool)

    denom = p0_val * (1.0 - p0_val)
    for t in range(n_steps):
        c_t = cadences[:, t]
        safe_max = np.minimum(cfg.lambda_max, (1.0 - cfg.e_floor) * (1.0 - p0_val) / np.maximum(c_t, 1e-6))
        disc = 1.0 / ((1.0 + 1.45 * excursions) ** 1.20)
        active = np.clip(0.45 + 0.45 * np.tanh(0.8 * l_vec + 0.6 * prev_pos), 0.0, cfg.lambda_max)
        base = np.where((l_vec > 0.0) | (prev_pos > 0.0), active, 0.38)
        lam = np.maximum(0.0, np.minimum(base * disc, safe_max))

        g_t = ((p_mat[:, t] - p0_val) / denom) * c_t
        e_t = np.maximum(cfg.e_floor, 1.0 + lam * g_t)
        raw_l = l_vec + np.log(e_t)
        excursions += ((l_vec > 0.0) & (raw_l <= 0.0)).astype(np.float64)
        l_vec = np.maximum(0.0, raw_l)
        prev_pos = np.maximum(0.0, g_t)
        max_l = np.maximum(max_l, l_vec)
        ever_fired |= l_vec >= thresh

    return ever_fired, max_l


class ENetSession:
    """ONNX Runtime CUDA-only session for ``enet_fp16.onnx`` (NEVER runs on CPU).

    Enforces:
    - :func:`sentinel.inference.gpu.require_gpu` hardware verification.
    - ``CUDAExecutionProvider`` with ``12 MB`` static memory limit and
      ``arena_extend_strategy="kSameAsRequested"``.
    - ``session.disable_cpu_ep_fallback = "1"`` so ORT refuses any graph node
      that would fall back to ``CPUExecutionProvider``.
    - Fixed batch buckets ``(1, 2, 4, 8, 16)`` to eliminate dynamic-shape VRAM churn.
    """

    def __init__(
        self,
        model_path: Path | str,
        *,
        device_id: int = 0,
        gpu_mem_limit_bytes: int = ENET_GPU_MEM_LIMIT_BYTES,
        manifest: ENetManifest | None = None,
        verify: bool = True,
        signing_public_key_pem: bytes | str | Any | None = None,
        require_signature: bool = False,
        vram_ledger: Any | None = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.device_id = int(device_id)
        self.gpu_mem_limit_bytes = int(gpu_mem_limit_bytes)
        self._vram_ledger = vram_ledger
        self._closed = False
        reserve_mb = max(1, math.ceil(self.gpu_mem_limit_bytes / (1024 * 1024)))
        if vram_ledger is not None:
            from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT  # noqa: PLC0415

            vram_ledger.reserve(SLOT_RISK_FORENSIC_ORT, "risk_enet", reserve_mb)
        try:
            self.gpu_info = require_gpu(self.device_id)

            if verify:
                self.manifest: ENetManifest | None = verify_enet_model(
                    self.model_path,
                    manifest,
                    signing_public_key_pem=signing_public_key_pem,
                    require_signature=require_signature,
                )
            else:
                self.manifest = manifest

            try:
                import onnxruntime as ort  # noqa: PLC0415
            except ImportError as exc:  # pragma: no cover - runtime dependent
                raise GPUUnavailableError("onnxruntime-gpu is not installed; E-Net requires CUDA") from exc

            available = list(ort.get_available_providers() or [])
            if CUDA_PROVIDER not in available:
                raise GPUUnavailableError(
                    f"{CUDA_PROVIDER} is not available in onnxruntime (available: {available})"
                )

            preload = getattr(ort, "preload_dlls", None)
            if preload is not None:
                try:
                    preload()
                except Exception:  # pragma: no cover
                    pass

            sess_options = ort.SessionOptions()
            sess_options.intra_op_num_threads = 1
            sess_options.inter_op_num_threads = 1
            sess_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            sess_options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
            sess_options.log_severity_level = 3

            self.disable_cpu_ep_fallback = "1"
            self.provider_options: dict[str, str] = {
                "device_id": str(self.device_id),
                "gpu_mem_limit": str(self.gpu_mem_limit_bytes),
                "arena_extend_strategy": "kSameAsRequested",
            }
            try:
                session = ort.InferenceSession(
                    str(self.model_path),
                    sess_options=sess_options,
                    providers=[(CUDA_PROVIDER, dict(self.provider_options))],
                )
            except Exception as exc:
                raise GPUUnavailableError(
                    f"Could not initialize CUDA-only ENetSession for {self.model_path.name}: {exc}"
                ) from exc

            active_providers = list(session.get_providers() or [])
            if not active_providers or active_providers[0] != CUDA_PROVIDER:
                raise GPUUnavailableError(
                    f"ENetSession refused non-CUDA primary provider (got {active_providers})"
                )
            if sess_options.get_session_config_entry("session.disable_cpu_ep_fallback") != "1":
                raise GPUUnavailableError("session.disable_cpu_ep_fallback must equal '1'")

            self._session = session
            self._sess_options = sess_options
            self.provider = CUDA_PROVIDER
            inputs = session.get_inputs()
            outputs = session.get_outputs()
            if len(inputs) != 1 or len(outputs) != 1:
                raise GPUUnavailableError("enet_fp16.onnx must have exactly 1 input and 1 output")
            self.input_name: str = inputs[0].name
            self.output_name: str = outputs[0].name
            # Pre-allocated host staging buffers per fixed bucket (zero per-frame heap churn).
            self._bucket_Staging: dict[int, np.ndarray] = {
                b: np.zeros((b, ENET_WINDOW_T, len(ENET_FEATURES)), dtype=np.float16) for b in ENET_BUCKETS
            }
        except Exception:
            if vram_ledger is not None:
                from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT  # noqa: PLC0415

                vram_ledger.release(SLOT_RISK_FORENSIC_ORT, "risk_enet")
            raise

    @property
    def session(self) -> Any:
        return self._session

    @property
    def delta_bound(self) -> float:
        return self.manifest.delta_bound if self.manifest is not None else ENET_DEFAULT_DELTA_BOUND

    def get_providers(self) -> list[str]:
        return list(self._session.get_providers() or [])

    def close(self) -> None:
        if not self._closed and self._vram_ledger is not None:
            from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT  # noqa: PLC0415

            self._vram_ledger.release(SLOT_RISK_FORENSIC_ORT, "risk_enet")
        self._closed = True
        self._session = None

    def infer_raw(self, windows: np.ndarray) -> np.ndarray:
        """Run FP16 E-Net over ``(N, T=8, D=25)`` sequences using fixed buckets ``(1, 2, 4, 8, 16)``.

        Returns:
            ``(N, P=10)`` float32 bounded log-density-ratio residuals in ``[-delta_bound, delta_bound]``.
        """
        arr = np.asarray(windows, dtype=np.float16)
        if arr.ndim == 2:
            arr = arr[None, :, :]
        if arr.ndim != 3 or arr.shape[1:] != (ENET_WINDOW_T, len(ENET_FEATURES)):
            raise ValueError(
                f"Expected windows of shape (N, {ENET_WINDOW_T}, {len(ENET_FEATURES)}), got {arr.shape}"
            )
        n_total = arr.shape[0]
        if n_total == 0:
            return np.zeros((0, len(ENET_PATTERNS)), dtype=np.float32)

        chunks: list[np.ndarray] = []
        max_b = ENET_BUCKETS[-1]
        for start in range(0, n_total, max_b):
            sub = arr[start : start + max_b]
            m = sub.shape[0]
            bucket = bucket_for_batch(m)
            buf = self._bucket_Staging[bucket]
            buf[:m] = sub
            if bucket > m:
                buf[m:] = 0
            raw_out = self._session.run([self.output_name], {self.input_name: buf})[0]
            out_arr = np.asarray(raw_out, dtype=np.float32)[:m]
            if out_arr.ndim == 3 and out_arr.shape[1] == 1:
                out_arr = out_arr[:, 0, :]
            if out_arr.shape != (m, len(ENET_PATTERNS)):
                raise RuntimeError(
                    f"Unexpected E-Net output shape {out_arr.shape}; expected {(m, len(ENET_PATTERNS))}"
                )
            chunks.append(np.clip(out_arr, -self.delta_bound, self.delta_bound))
        return np.vstack(chunks)

    def infer_tilted_evalues(
        self,
        windows: np.ndarray,
        *,
        pattern: str | None = None,
        null_residuals: Sequence[float] | np.ndarray | None = None,
    ) -> np.ndarray:
        """Return log-MGF tilt-centered step e-values ``tilde_e`` satisfying ``E_{H0}[tilde_e] <= 1``."""
        raw = self.infer_raw(windows)
        mgf_map = self.manifest.null_mgf_log_z if self.manifest is not None else {}
        if pattern is not None:
            if pattern not in PATTERNS:
                raise ValueError(f"unknown pattern {pattern!r}")
            p_idx = ENET_PATTERNS.index(pattern)
            return tilt_center_log_mgf(
                raw[:, p_idx],
                manifest_log_z=float(mgf_map.get(pattern, 0.0)),
                null_residuals=null_residuals,
                delta_bound=self.delta_bound,
            )

        out = np.empty_like(raw, dtype=np.float64)
        for idx, pat in enumerate(ENET_PATTERNS):
            out[:, idx] = tilt_center_log_mgf(
                raw[:, idx],
                manifest_log_z=float(mgf_map.get(pat, 0.0)),
                null_residuals=null_residuals,
                delta_bound=self.delta_bound,
            )
        return out
