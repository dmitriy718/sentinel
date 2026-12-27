"""First-order kinematic covariance, Laplace epistemic variance, probit-attenuated
scoring, and online regime-stratified Adaptive Conformal Inference (ACI).

Mathematical formulation (Blueprint §5.2.1 & §5.2.3):
- Standardized allowlisted feature vector ``z_t in [-5, 5]^d`` (``d <= 18``).
- Diagonal observation variance ``Sigma_{obs,t} = diag(sigma_{1,t}^2, ..., sigma_{d,t}^2)``
  derived from ByteTrack Kalman innovation Mahalanobis ratio (``CHI2_4_95``) and
  RTMPose-t SimCC confidence ``c_{k,t} in [0.3, 1.0]`` (``sigma^2 propto (1 - c)^2``).
- IRLS Laplace inverse Hessian ``H^-1 in R^{(d+1)x(d+1)}``.
- Contractions executed on PyTorch ``cuda:0`` via ``torch.einsum`` whenever CUDA is
  available (and strictly enforced via ``require_gpu()`` when ``require_cuda=True``):
    ``sigma_ale^2 = w^T Sigma_obs w``
    ``sigma_epi^2 = z_tilde^T H^-1 z_tilde``
    ``eta_eff = (w^T z + b) / sqrt(1 + (pi / 8) * (sigma_ale^2 + sigma_epi^2))``
- Online Regime-Stratified Adaptive Conformal Inference across
  ``{low_crowd, dense_crowd} x {day, night_low_fps}`` with sliding nonconformity
  buffers ``S_r``, conformal p-value ``p_conf``, miscoverage update
  ``alpha_{t+1} = clip(alpha_t + gamma * (alpha_target - err_t), 1e-4, 0.15)``,
  and OOD auto-abstention when ``sigma_epi > tau_ood``.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

try:
    import torch
except ImportError:  # sentinel-core (API/worker) image intentionally omits torch
    torch = None  # type: ignore[assignment]

from sentinel.inference.gpu import require_gpu
from sentinel.patterns.catalog import FEATURE_ALLOWLIST, PATTERNS
from sentinel.patterns.settings import CalibrationParams

Z_CLIP = 5.0
PI_OVER_EIGHT = math.pi / 8.0
CHI2_4_95 = 9.4877

KEYPOINT_FEATURES: frozenset[str] = frozenset(
    {
        "wrist_peak_speed",
        "wrist_peak_accel",
        "limb_energy_asymmetry",
        "hip_descent_speed",
        "aspect_change",
        "raised_arm",
        "object_wrist_distance",
        "facing_valid",
        "pocket_tuck_ratio",
        "wrist_torso_dwell_s",
        "crouch_shield_ratio",
    }
)

CROWD_AXES = ("low_crowd", "dense_crowd")
CADENCE_AXES = ("day", "night_low_fps")
SCENE_REGIMES: tuple[str, ...] = tuple(
    f"{crowd}:{cadence}" for crowd in CROWD_AXES for cadence in CADENCE_AXES
)

ALPHA_MIN = 1e-4
ALPHA_MAX = 0.15
DEFAULT_ALPHA_TARGET = 0.05
DEFAULT_ACI_GAMMA = 0.005
DEFAULT_TAU_OOD = 1.25
DEFAULT_PRIOR_EPISTEMIC_VAR = 0.025


def validate_allowlisted_features(features: Mapping[str, Any]) -> dict[str, float]:
    """Validate that every key is in ``FEATURE_ALLOWLIST`` and every value is finite."""
    if not isinstance(features, Mapping):
        raise ValueError("features must be a mapping of allowlisted scalar names to floats")
    cleaned: dict[str, float] = {}
    for key, raw in features.items():
        if key not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
        if isinstance(raw, bool) or not isinstance(raw, (int, float, np.floating, np.integer)):
            raise ValueError(f"feature {key!r} must be a finite real scalar")
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"feature {key!r} is not finite")
        cleaned[key] = val
    return cleaned


@dataclass(frozen=True)
class ObservationUncertainty:
    """Per-group kinematic measurement uncertainty inputs from ByteTrack & RTMPose-t."""

    mahalanobis_ratio: float = 0.20  # d_M^2 / CHI2_4_95 (>= 0; > 1 indicates gate violation)
    mean_kp_conf: float = 0.88  # SimCC keypoint confidence in [0.3, 1.0]
    min_kp_conf: float = 0.78
    gate_violation: bool = False
    feature_variances: Mapping[str, float] | None = None


@dataclass(frozen=True)
class UncertaintyEval:
    pattern: str
    raw_logit: float
    eta_eff: float
    prob_raw: float
    prob_attenuated: float
    sigma_ale_sq: float
    sigma_epi_sq: float
    sigma_ale: float
    sigma_epi: float
    ood_abstain: bool


def _sigmoid_scalar(x: float) -> float:
    if x >= 0.0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def build_observation_variance(
    feature_names: Sequence[str],
    obs: ObservationUncertainty | None = None,
) -> np.ndarray:
    """Diagonal entries of ``Sigma_{obs,t}`` in standardized feature space."""
    obs = obs or ObservationUncertainty()
    c_mean = min(1.0, max(0.3, float(obs.mean_kp_conf)))
    c_min = min(1.0, max(0.3, float(obs.min_kp_conf)))
    maha = min(6.0, max(0.0, float(obs.mahalanobis_ratio)))
    if obs.gate_violation:
        maha = max(maha, 1.5)

    # Pose variance scales as (1 - c)^2 for c in [0.3, 1.0]; Kalman variance scales with d_M^2 / CHI2_4_95.
    pose_var = 1.25 * ((1.0 - c_mean) ** 2) + 0.35 * ((1.0 - c_min) ** 2)
    kalman_var = 0.08 * maha

    overrides = obs.feature_variances or {}
    out = np.empty(len(feature_names), dtype=np.float32)
    for idx, name in enumerate(feature_names):
        if name not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {name!r} is not allowlisted")
        if name in overrides:
            v = float(overrides[name])
            if not math.isfinite(v) or v < 0.0:
                raise ValueError(f"invalid variance override for {name!r}")
            out[idx] = v
        elif name in KEYPOINT_FEATURES:
            out[idx] = pose_var + 0.5 * kalman_var
        else:
            out[idx] = kalman_var + 0.25 * pose_var
    return out


def _validate_psd_matrix(mat: np.ndarray) -> np.ndarray:
    sym = 0.5 * (mat + mat.T)
    if not np.all(np.isfinite(sym)):
        raise ValueError("H^-1 matrix must contain only finite values")
    eigvals = np.linalg.eigvalsh(sym.astype(np.float64))
    if float(np.min(eigvals)) < -1e-6:
        raise ValueError("H^-1 matrix must be positive semi-definite")
    return sym


def unpack_hessian_inv(
    feature_names: Sequence[str],
    hessian_spec: Mapping[str, Any] | Sequence[Sequence[float]] | np.ndarray | None,
    *,
    prior_var: float = DEFAULT_PRIOR_EPISTEMIC_VAR,
) -> np.ndarray:
    """Reconstruct PSD ``H^-1 in R^{(d+1)x(d+1)}`` from persisted ``hessian_diag_json``."""
    dim = len(feature_names) + 1
    default = np.eye(dim, dtype=np.float32) * float(max(0.0, prior_var))
    if hessian_spec is None:
        return default

    if isinstance(hessian_spec, np.ndarray):
        mat = np.asarray(hessian_spec, dtype=np.float32)
        if mat.shape != (dim, dim):
            raise ValueError(f"H^-1 shape mismatch: expected {(dim, dim)}, got {mat.shape}")
        return _validate_psd_matrix(mat)

    if isinstance(hessian_spec, Mapping):
        if "matrix" in hessian_spec and hessian_spec["matrix"] is not None:
            mat = np.asarray(hessian_spec["matrix"], dtype=np.float32)
            if mat.shape != (dim, dim):
                raise ValueError(f"H^-1 shape mismatch: expected {(dim, dim)}, got {mat.shape}")
            return _validate_psd_matrix(mat)
        diag_raw = hessian_spec.get("diag")
        if isinstance(diag_raw, Sequence) and len(diag_raw) == dim:
            diag_vec = np.maximum(0.0, np.asarray(diag_raw, dtype=np.float32))
            if not np.all(np.isfinite(diag_vec)):
                raise ValueError("H^-1 diagonal must contain only finite values")
            low_rank_u = hessian_spec.get("low_rank_u")
            if isinstance(low_rank_u, Sequence) and len(low_rank_u) == dim:
                u = np.asarray(low_rank_u, dtype=np.float32)
                if u.ndim == 2 and u.shape[0] == dim:
                    uu_t = u @ u.T
                    rem_diag = np.maximum(0.0, diag_vec - np.diag(uu_t))
                    mat = uu_t + np.diag(rem_diag)
                    return _validate_psd_matrix(mat)
            return np.diag(diag_vec)
        return default

    mat = np.asarray(hessian_spec, dtype=np.float32)
    if mat.shape != (dim, dim):
        raise ValueError(f"H^-1 shape mismatch: expected {(dim, dim)}, got {mat.shape}")
    return _validate_psd_matrix(mat)


def effective_weights_and_bias(
    pattern: str,
    calibration: CalibrationParams | None = None,
) -> tuple[tuple[str, ...], np.ndarray, float]:
    """Return ``(feature_names, w_eff, b_eff)`` matching :func:`score_pattern`'s exact logit."""
    if pattern not in PATTERNS:
        raise ValueError(f"unknown pattern {pattern!r}")
    spec = PATTERNS[pattern]
    names = tuple(spec.priors.keys())
    w = np.array([spec.priors[n].weight for n in names], dtype=np.float32)
    b = float(spec.bias)

    if calibration is not None:
        scale = float(calibration.scale)
        if calibration.kind == "full" and calibration.weights:
            w = np.array(
                [float(calibration.weights.get(n, spec.priors[n].weight)) for n in names],
                dtype=np.float32,
            )
            w = scale * w
            b = scale * float(calibration.bias)
        else:
            w = scale * w
            b = scale * b + float(calibration.bias)
    return names, w, b


def standardize_pattern_features(
    pattern: str,
    features: Mapping[str, Any],
    *,
    mean_override: Mapping[str, float] | None = None,
) -> np.ndarray:
    """Validate against ``FEATURE_ALLOWLIST`` and standardize to ``z_t in [-5, 5]^d``."""
    clean = validate_allowlisted_features(features)
    spec = PATTERNS[pattern]
    missing = [k for k in spec.priors if k not in clean]
    if missing:
        raise ValueError(f"missing features for {pattern}: {missing}")
    z = np.empty(len(spec.priors), dtype=np.float32)
    for idx, (key, prior) in enumerate(spec.priors.items()):
        mean = float((mean_override or {}).get(key, prior.mean))
        std = float(prior.std) if prior.std else 1.0
        val = (clean[key] - mean) / std
        z[idx] = min(Z_CLIP, max(-Z_CLIP, val))
    return z


class CudaUncertaintyProjector:
    """Batched FP32/FP16 tensor contractions for ``(sigma_ale^2, sigma_epi^2, eta_eff)``.

    Executes ``torch.einsum`` on ``cuda:<device_index>`` whenever CUDA is available.
    When ``require_cuda=True``, validates the GPU upfront with :func:`require_gpu`
    and raises :class:`GPUUnavailableError` if no CUDA GPU is usable.
    """

    def __init__(
        self,
        *,
        device_index: int = 0,
        require_cuda: bool = False,
        tau_ood: float = DEFAULT_TAU_OOD,
        dtype: Any = None,
    ) -> None:
        self.device_index = int(device_index)
        self.require_cuda = bool(require_cuda)
        self.tau_ood = float(tau_ood)
        self.dtype = (torch.float32 if torch is not None else np.float32) if dtype is None else dtype
        if self.require_cuda:
            require_gpu(self.device_index)
            assert torch is not None
            self.device: Any = torch.device(f"cuda:{self.device_index}")
        elif torch is not None and torch.cuda.is_available():
            self.device = torch.device(f"cuda:{self.device_index}")
        elif torch is not None:
            self.device = torch.device("cpu")
        else:
            self.device = None

    def evaluate_batch(
        self,
        pattern: str,
        features_batch: Sequence[Mapping[str, Any]],
        *,
        calibration: CalibrationParams | None = None,
        hessian_inv: Mapping[str, Any] | np.ndarray | None = None,
        observations: Sequence[ObservationUncertainty | None] | None = None,
        mean_override: Mapping[str, float] | None = None,
    ) -> list[UncertaintyEval]:
        if self.require_cuda and (torch is None or self.device is None or self.device.type != "cuda"):  # pragma: no cover - defensive
            require_gpu(self.device_index)
        if not features_batch:
            return []

        names, w_np, b_eff = effective_weights_and_bias(pattern, calibration)
        bsz = len(features_batch)
        dim = len(names)

        z_batch = np.empty((bsz, dim), dtype=np.float32)
        sigma_obs_batch = np.empty((bsz, dim), dtype=np.float32)
        for i, feat_map in enumerate(features_batch):
            z_batch[i] = standardize_pattern_features(pattern, feat_map, mean_override=mean_override)
            obs_i = observations[i] if observations is not None and i < len(observations) else None
            sigma_obs_batch[i] = build_observation_variance(names, obs_i)

        h_inv_np = unpack_hessian_inv(names, hessian_inv)

        if torch is not None and self.device is not None:
            with torch.no_grad():
                z_t = torch.as_tensor(z_batch, dtype=self.dtype, device=self.device)
                obs_t = torch.as_tensor(sigma_obs_batch, dtype=self.dtype, device=self.device)
                w_t = torch.as_tensor(w_np, dtype=self.dtype, device=self.device)
                h_inv_t = torch.as_tensor(h_inv_np, dtype=self.dtype, device=self.device)

                ones = torch.ones((bsz, 1), dtype=self.dtype, device=self.device)
                z_tilde = torch.cat([z_t, ones], dim=1)

                raw_logits = torch.einsum("bd,d->b", z_t, w_t) + float(b_eff)
                w_sq = w_t * w_t
                sigma_ale_sq_t = torch.clamp(torch.einsum("bd,d->b", obs_t, w_sq), min=0.0)
                sigma_epi_sq_t = torch.clamp(torch.einsum("bi,ij,bj->b", z_tilde, h_inv_t, z_tilde), min=0.0)

                denom = torch.sqrt(1.0 + PI_OVER_EIGHT * (sigma_ale_sq_t + sigma_epi_sq_t))
                eta_eff_t = raw_logits / denom

                raw_cpu = raw_logits.detach().to(device="cpu", dtype=torch.float64).numpy()
                eta_cpu = eta_eff_t.detach().to(device="cpu", dtype=torch.float64).numpy()
                ale_cpu = sigma_ale_sq_t.detach().to(device="cpu", dtype=torch.float64).numpy()
                epi_cpu = sigma_epi_sq_t.detach().to(device="cpu", dtype=torch.float64).numpy()
        else:
            z64 = z_batch.astype(np.float64)
            obs64 = sigma_obs_batch.astype(np.float64)
            w64 = w_np.astype(np.float64)
            h64 = h_inv_np.astype(np.float64)
            z_tilde_np = np.concatenate([z64, np.ones((bsz, 1), dtype=np.float64)], axis=1)
            raw_cpu = np.einsum("bd,d->b", z64, w64) + float(b_eff)
            ale_cpu = np.maximum(0.0, np.einsum("bd,d->b", obs64, w64 * w64))
            epi_cpu = np.maximum(0.0, np.einsum("bi,ij,bj->b", z_tilde_np, h64, z_tilde_np))
            eta_cpu = raw_cpu / np.sqrt(1.0 + PI_OVER_EIGHT * (ale_cpu + epi_cpu))

        out: list[UncertaintyEval] = []
        for i in range(bsz):
            ale_sq = max(0.0, float(ale_cpu[i]))
            epi_sq = max(0.0, float(epi_cpu[i]))
            epi_sd = math.sqrt(epi_sq)
            ale_sd = math.sqrt(ale_sq)
            r_logit = float(raw_cpu[i])
            e_logit = float(eta_cpu[i])
            out.append(
                UncertaintyEval(
                    pattern=pattern,
                    raw_logit=r_logit,
                    eta_eff=e_logit,
                    prob_raw=_sigmoid_scalar(r_logit),
                    prob_attenuated=_sigmoid_scalar(e_logit),
                    sigma_ale_sq=ale_sq,
                    sigma_epi_sq=epi_sq,
                    sigma_ale=ale_sd,
                    sigma_epi=epi_sd,
                    ood_abstain=bool(epi_sd > self.tau_ood),
                )
            )
        return out

    def evaluate(
        self,
        pattern: str,
        features: Mapping[str, Any],
        *,
        calibration: CalibrationParams | None = None,
        hessian_inv: Mapping[str, Any] | np.ndarray | None = None,
        observation: ObservationUncertainty | None = None,
        mean_override: Mapping[str, float] | None = None,
    ) -> UncertaintyEval:
        return self.evaluate_batch(
            pattern,
            [features],
            calibration=calibration,
            hessian_inv=hessian_inv,
            observations=[observation],
            mean_override=mean_override,
        )[0]


def classify_scene_regime(
    *,
    person_count: int = 1,
    effective_fps: float = 15.0,
    min_fps: float = 8.0,
    is_night: bool = False,
    dense_threshold: int = 5,
) -> str:
    """Map scene density and lighting/frame-cadence into the 2x2 regime grid."""
    crowd = "dense_crowd" if int(person_count) >= int(dense_threshold) else "low_crowd"
    low_cadence = bool(is_night) or (0.0 < float(effective_fps) < max(float(min_fps) * 1.08, 7.5))
    cadence = "night_low_fps" if low_cadence else "day"
    return f"{crowd}:{cadence}"


@dataclass(frozen=True)
class ConformalDecision:
    regime: str
    eta_eff: float
    p_conf: float
    alpha_t: float
    quantile_threshold: float
    conformal_alert: bool
    abstained_ood: bool
    buffer_len: int


class RegimeAdaptiveConformal:
    """Online Regime-Stratified Adaptive Conformal Inference (Gibbs & Candès 2021).

    Maintains sliding nonconformity buffers ``S_r`` across the 4 scene regimes
    ``{low_crowd, dense_crowd} x {day, night_low_fps}`` and adapts ``alpha_t``:
        ``alpha_{t+1} = clip(alpha_t + gamma * (alpha_target - err_t), 1e-4, 0.15)``
    """

    def __init__(
        self,
        *,
        alpha_target: float = DEFAULT_ALPHA_TARGET,
        gamma: float = DEFAULT_ACI_GAMMA,
        buffer_size: int = 256,
        tau_ood: float = DEFAULT_TAU_OOD,
        warm_start_scores: Mapping[str, Sequence[float]] | None = None,
    ) -> None:
        if not (ALPHA_MIN <= alpha_target <= ALPHA_MAX):
            raise ValueError(f"alpha_target must be in [{ALPHA_MIN}, {ALPHA_MAX}]")
        if gamma <= 0.0 or gamma > 0.5:
            raise ValueError("gamma must be in (0, 0.5]")
        self.alpha_target = float(alpha_target)
        self.gamma = float(gamma)
        self.buffer_size = max(16, int(buffer_size))
        self.tau_ood = float(tau_ood)
        self._buffers: dict[str, deque[float]] = {
            r: deque(maxlen=self.buffer_size) for r in SCENE_REGIMES
        }
        self._alpha: dict[str, float] = {r: self.alpha_target for r in SCENE_REGIMES}
        if warm_start_scores:
            for regime, vals in warm_start_scores.items():
                if regime in self._buffers:
                    for v in vals:
                        fv = float(v)
                        if math.isfinite(fv):
                            self._buffers[regime].append(fv)

    def alpha_for(self, regime: str) -> float:
        if regime not in self._alpha:
            raise ValueError(f"unknown scene regime {regime!r}")
        return self._alpha[regime]

    def buffer_for(self, regime: str) -> tuple[float, ...]:
        if regime not in self._buffers:
            raise ValueError(f"unknown scene regime {regime!r}")
        return tuple(self._buffers[regime])

    def seed_null_scores(self, regime: str, scores: Sequence[float]) -> None:
        if regime not in self._buffers:
            raise ValueError(f"unknown scene regime {regime!r}")
        buf = self._buffers[regime]
        for s in scores:
            fs = float(s)
            if math.isfinite(fs):
                buf.append(fs)

    def conformal_pvalue(self, regime: str, eta_eff: float) -> float:
        """``p_conf = (1 + sum_{s in S_r} 1{s >= eta_eff}) / (|S_r| + 1)``."""
        if regime not in self._buffers:
            raise ValueError(f"unknown scene regime {regime!r}")
        buf = self._buffers[regime]
        n = len(buf)
        if n == 0:
            return 1.0
        arr = np.fromiter(buf, dtype=np.float64, count=n)
        ge_count = int(np.sum(arr >= float(eta_eff)))
        return float((1 + ge_count) / (n + 1))

    def quantile_threshold(self, regime: str) -> float:
        """Finite-sample ``(1 - alpha_t)`` conformal threshold over ``S_r``."""
        if regime not in self._buffers:
            raise ValueError(f"unknown scene regime {regime!r}")
        buf = self._buffers[regime]
        n = len(buf)
        if n == 0:
            return math.inf
        alpha_t = self._alpha[regime]
        arr = np.sort(np.fromiter(buf, dtype=np.float64, count=n))
        # Finite-sample conformal rank ceil((n + 1) * (1 - alpha_t)) - 1
        rank = int(math.ceil((n + 1) * (1.0 - alpha_t))) - 1
        if rank >= n:
            return float(arr[-1]) + 1e-6
        return float(arr[max(0, rank)])

    def null_baseline_prob(self, regime: str, *, fallback_p0: float = 0.16) -> float:
        """Conformal upper quantile under ``H_0`` mapped to probability ``p_0 in [0.03, 0.75]``."""
        buf = self._buffers.get(regime)
        if not buf or len(buf) < 8:
            return float(min(0.75, max(0.03, fallback_p0)))
        arr = np.sort(np.fromiter(buf, dtype=np.float64, count=len(buf)))
        # Upper (1 - alpha_target) quantile under H0 as null baseline p_0
        q_idx = min(len(arr) - 1, max(0, int(math.ceil(len(arr) * (1.0 - self.alpha_target))) - 1))
        p0 = _sigmoid_scalar(float(arr[q_idx]))
        return float(min(0.75, max(0.03, p0)))

    def observe(
        self,
        eta_eff: float,
        *,
        regime: str,
        sigma_epi: float = 0.0,
        is_null_sample: bool = True,
        false_alert_feedback: bool | None = None,
    ) -> ConformalDecision:
        """Compute conformal p-value, check OOD abstention, and run ACI ``alpha_t`` step.

        When ``is_null_sample=True`` (background / non-event stream or confirmed negative),
        any exceedance ``p_conf <= alpha_t`` constitutes a miscoverage event ``err_t = 1``
        under ``H_0``; ``false_alert_feedback`` overrides ``err_t`` directly when operator
        or oracle label feedback is supplied. The nonconformity buffer ``S_r`` is updated
        after evaluating ``p_conf`` so exchangeability is strictly preserved.
        """
        if regime not in self._buffers:
            raise ValueError(f"unknown scene regime {regime!r}")
        eta = float(eta_eff)
        epi = float(sigma_epi)
        alpha_t = self._alpha[regime]
        abstained = bool(epi > self.tau_ood)

        p_conf = self.conformal_pvalue(regime, eta)
        q_thresh = self.quantile_threshold(regime)
        conformal_alert = (not abstained) and (p_conf <= alpha_t) and (len(self._buffers[regime]) >= 4)

        if not abstained:
            if false_alert_feedback is not None:
                err_t = 1.0 if false_alert_feedback else 0.0
                new_alpha = alpha_t + self.gamma * (self.alpha_target - err_t)
                self._alpha[regime] = float(min(ALPHA_MAX, max(ALPHA_MIN, new_alpha)))
            elif is_null_sample and len(self._buffers[regime]) >= 4:
                err_t = 1.0 if (eta > q_thresh or p_conf <= alpha_t) else 0.0
                new_alpha = alpha_t + self.gamma * (self.alpha_target - err_t)
                self._alpha[regime] = float(min(ALPHA_MAX, max(ALPHA_MIN, new_alpha)))

            if is_null_sample:
                self._buffers[regime].append(eta)

        return ConformalDecision(
            regime=regime,
            eta_eff=eta,
            p_conf=p_conf,
            alpha_t=alpha_t,
            quantile_threshold=q_thresh,
            conformal_alert=conformal_alert,
            abstained_ood=abstained,
            buffer_len=len(self._buffers[regime]),
        )

    def snapshot(self) -> dict[str, dict[str, float | int]]:
        out: dict[str, dict[str, float | int]] = {}
        for r in SCENE_REGIMES:
            q = self.quantile_threshold(r)
            out[r] = {
                "alpha": round(self._alpha[r], 5),
                "buffer_len": len(self._buffers[r]),
                "quantile_logit": round(q, 4) if math.isfinite(q) else 0.0,
                "p0": round(self.null_baseline_prob(r), 4),
            }
        return out
