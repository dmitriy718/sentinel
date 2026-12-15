"""Horvitz-Thompson Debiased IRLS, James-Stein Camera-to-Site Shrinkage,
Benjamini-Hochberg Multi-Camera FDR, and Empirical-Bernstein Precision Bounds.

Mathematical formulation (Blueprint §5.2.4):
- Propensity clamping ``pi_i in [0.01, 1.0]`` (``1.0`` for alert-triggered labeled events).
- Inverse-propensity Horvitz-Thompson weighted IRLS log-likelihood:
    ``w_i^{HT} = role_weight_i / pi_i``
  solved with damped Newton steps on PyTorch CUDA (float64 parity), persisting
  ``hessian_diag_json`` (``diag(H^-1)`` + top rank-4 Cholesky factors + full small matrix).
- James-Stein camera-to-site intercept shrinkage:
    ``B_c = sigma_c^2 / (sigma_c^2 + tau_site^2)``,
    ``beta_shrunk_c = (1 - B_c) * beta_hat_c + B_c * beta_site_mean``.
- Benjamini-Hochberg step-up FDR across ``M`` eligible cameras (``q_fdr = 0.05``):
    ``p_{(k)} <= (k / M) * q_fdr``.
- Empirical-Bernstein (Maurer & Pontil 2009) precision confidence bounds.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

try:
    import torch
except ImportError:  # sentinel-core (API/worker) image intentionally omits torch
    torch = None  # type: ignore[assignment]

from sentinel.inference.gpu import require_gpu
from sentinel.patterns import catalog
from sentinel.risk.conformal import SCENE_REGIMES, Z_CLIP, validate_allowlisted_features

MIN_PROPENSITY = 0.01
MAX_PROPENSITY = 1.0
DEFAULT_FDR_Q = 0.05


def clamp_propensity(propensity: float | None) -> float:
    """Validate and clamp inclusion propensity ``pi_i`` into ``[0.01, 1.0]``."""
    if propensity is None:
        return MAX_PROPENSITY
    val = float(propensity)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"sampling_propensity must be finite and > 0, got {propensity!r}")
    return float(min(MAX_PROPENSITY, max(MIN_PROPENSITY, val)))


@dataclass(frozen=True)
class PropensityObservation:
    features: dict[str, float]
    label: int  # 1 or 0
    role_weight: float = 1.0
    propensity: float = 1.0
    camera_id: int | None = None

    @property
    def ht_weight(self) -> float:
        return float(max(1e-6, float(self.role_weight)) / clamp_propensity(self.propensity))


@dataclass(frozen=True)
class DebiasedFitResult:
    kind: str  # "platt" | "full"
    weights: dict[str, float] | None
    bias: float
    scale: float
    hessian_inv: np.ndarray
    hessian_diag_json: dict[str, Any]
    conformal_q_json: dict[str, Any]
    eprocess_cfg_json: dict[str, Any]


def _logit_prior_clean(pattern: str, features: Mapping[str, float]) -> float:
    spec = catalog.PATTERNS[pattern]
    z = float(spec.bias)
    for name, prior in spec.priors.items():
        x = float(features.get(name, prior.mean))
        std = float(prior.std) if prior.std else 1.0
        val = max(-Z_CLIP, min(Z_CLIP, (x - prior.mean) / std))
        z += prior.weight * val
    return z


def _standardized_vec(pattern: str, features: Mapping[str, float]) -> np.ndarray:
    spec = catalog.PATTERNS[pattern]
    out = np.empty(len(spec.priors), dtype=np.float64)
    for idx, (name, prior) in enumerate(spec.priors.items()):
        x = float(features.get(name, prior.mean))
        std = float(prior.std) if prior.std else 1.0
        out[idx] = max(-Z_CLIP, min(Z_CLIP, (x - prior.mean) / std))
    return out


def solve_ht_irls(
    x: np.ndarray,
    y: np.ndarray,
    ht_weights: np.ndarray,
    w0: np.ndarray,
    lam: np.ndarray,
    *,
    iterations: int = 60,
    require_cuda: bool = False,
    device_index: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Damped Newton / IRLS solver in float64 on PyTorch CUDA (when available) returning ``(w, H^-1)``."""
    if require_cuda:
        require_gpu(device_index)
        assert torch is not None
        device: Any = torch.device(f"cuda:{device_index}")
    elif torch is not None and torch.cuda.is_available():
        device = torch.device(f"cuda:{device_index}")
    elif torch is not None:
        device = torch.device("cpu")
    else:
        device = None

    x_np = np.asarray(x, dtype=np.float64)
    y_np = np.asarray(y, dtype=np.float64)
    sw_np = np.asarray(ht_weights, dtype=np.float64)
    w0_np = np.asarray(w0, dtype=np.float64)
    lam_np = np.asarray(lam, dtype=np.float64)

    if torch is None or device is None:
        w_cur = w0_np.copy()
        dim = w_cur.shape[0]
        reg_diag_np = np.diag(2.0 * lam_np + 1e-8)

        def _obj_np(cand_np: np.ndarray) -> float:
            eta_c = np.clip(x_np @ cand_np, -30.0, 30.0)
            softplus = np.log1p(np.exp(-np.abs(eta_c))) + np.maximum(eta_c, 0.0)
            nll = float(np.sum(sw_np * (softplus - y_np * eta_c)))
            pen = float(np.sum(lam_np * ((cand_np - w0_np) ** 2)))
            return nll + pen

        cur_loss = _obj_np(w_cur)
        for _ in range(iterations):
            eta_np = np.clip(x_np @ w_cur, -30.0, 30.0)
            p_np = 1.0 / (1.0 + np.exp(-eta_np))
            grad_np = x_np.T @ (sw_np * (p_np - y_np)) + 2.0 * lam_np * (w_cur - w0_np)
            fisher_np = sw_np * p_np * (1.0 - p_np)
            hess_np = (x_np * fisher_np[:, None]).T @ x_np + reg_diag_np
            step_np = np.linalg.solve(hess_np, grad_np)

            step_scale = 1.0
            for _ls in range(10):
                cand_np = w_cur - step_scale * step_np
                cand_loss = _obj_np(cand_np)
                if cand_loss <= cur_loss + 1e-10:
                    w_cur = cand_np
                    cur_loss = cand_loss
                    break
                step_scale *= 0.5
            else:
                w_cur = w_cur - step_scale * step_np
                cur_loss = _obj_np(w_cur)

            if float(np.max(np.abs(step_scale * step_np))) < 1e-8:
                break

        eta_f_np = np.clip(x_np @ w_cur, -30.0, 30.0)
        p_f_np = 1.0 / (1.0 + np.exp(-eta_f_np))
        hess_final_np = (x_np * (sw_np * p_f_np * (1.0 - p_f_np))[:, None]).T @ x_np + reg_diag_np
        h_inv_np = np.linalg.solve(hess_final_np, np.eye(dim, dtype=np.float64))
        h_inv_np = 0.5 * (h_inv_np + h_inv_np.T)
        return w_cur, h_inv_np

    with torch.no_grad():
        x_t = torch.as_tensor(x_np, dtype=torch.float64, device=device)
        y_t = torch.as_tensor(y_np, dtype=torch.float64, device=device)
        sw_t = torch.as_tensor(sw_np, dtype=torch.float64, device=device)
        w0_t = torch.as_tensor(w0_np, dtype=torch.float64, device=device)
        lam_t = torch.as_tensor(lam_np, dtype=torch.float64, device=device)

        w_t = w0_t.clone()
        dim = w_t.shape[0]
        reg_diag = torch.diag(2.0 * lam_t + 1e-8)

        def _obj(cand: torch.Tensor) -> float:
            eta_c = torch.clamp(x_t @ cand, -30.0, 30.0)
            # Stable binary cross-entropy: log(1 + exp(eta)) - y * eta
            nll = torch.sum(sw_t * (torch.nn.functional.softplus(eta_c) - y_t * eta_c))
            pen = torch.sum(lam_t * ((cand - w0_t) ** 2))
            return float((nll + pen).item())

        cur_loss = _obj(w_t)
        hess_t = reg_diag.clone()
        for _ in range(iterations):
            eta = torch.clamp(x_t @ w_t, -30.0, 30.0)
            p = torch.sigmoid(eta)
            grad = x_t.T @ (sw_t * (p - y_t)) + 2.0 * lam_t * (w_t - w0_t)
            fisher_w = sw_t * p * (1.0 - p)
            hess_t = (x_t * fisher_w[:, None]).T @ x_t + reg_diag
            step = torch.linalg.solve(hess_t, grad)

            # Backtracking damped Newton step guarantees global convergence under large HT weights.
            step_scale = 1.0
            for _ls in range(10):
                cand = w_t - step_scale * step
                cand_loss = _obj(cand)
                if cand_loss <= cur_loss + 1e-10:
                    w_t = cand
                    cur_loss = cand_loss
                    break
                step_scale *= 0.5
            else:
                w_t = w_t - step_scale * step
                cur_loss = _obj(w_t)

            if float(torch.max(torch.abs(step_scale * step)).item()) < 1e-8:
                break

        # Recompute final Hessian at converged w* and invert for Laplace covariance H^-1.
        eta_f = torch.clamp(x_t @ w_t, -30.0, 30.0)
        p_f = torch.sigmoid(eta_f)
        hess_final = (x_t * (sw_t * p_f * (1.0 - p_f))[:, None]).T @ x_t + reg_diag
        eye = torch.eye(dim, dtype=torch.float64, device=device)
        h_inv_t = torch.linalg.solve(hess_final, eye)
        h_inv_t = 0.5 * (h_inv_t + h_inv_t.T)

        w_out = w_t.detach().cpu().numpy()
        h_inv_out = h_inv_t.detach().cpu().numpy()
    return w_out, h_inv_out


def serialize_hessian_inv(
    feature_names: Sequence[str],
    hessian_inv: np.ndarray,
    *,
    rank: int = 4,
) -> dict[str, Any]:
    """Serialize ``diag(H^-1)`` and top rank-4 symmetric Cholesky/eigen factors."""
    mat = 0.5 * (np.asarray(hessian_inv, dtype=np.float64) + np.asarray(hessian_inv, dtype=np.float64).T)
    eigvals, eigvecs = np.linalg.eigh(mat)
    eigvals = np.maximum(eigvals, 0.0)
    psd_mat = (eigvecs * eigvals[None, :]) @ eigvecs.T

    diag_vec = np.maximum(0.0, np.diag(psd_mat))
    # Extract top rank-k factor of residual off-diagonal covariance (or full covariance factor)
    order = np.argsort(eigvals)[::-1]
    k = min(int(rank), mat.shape[0])
    top_idx = order[:k]
    u_full = eigvecs[:, top_idx] * np.sqrt(eigvals[top_idx])[None, :]

    return {
        "feature_order": [*feature_names, "_intercept"],
        "diag": [round(float(v), 8) for v in diag_vec],
        "low_rank_u": [[round(float(v), 8) for v in row] for row in u_full],
        "matrix": [[round(float(v), 8) for v in row] for row in psd_mat],
    }


def james_stein_camera_intercepts(
    camera_estimates: Mapping[int, tuple[float, float]],
) -> dict[int, dict[str, float]]:
    """Shrink per-camera log-odds intercepts toward the site mean via James-Stein factor.

    Args:
        camera_estimates: ``camera_id -> (beta_hat_c, sigma_c_sq)`` where ``sigma_c_sq > 0``
            is the within-camera Laplace posterior intercept variance.

    Returns:
        ``camera_id -> {"raw": beta_hat_c, "shrunk": beta_tilde_c, "B_c": B_c, "sigma_sq": sigma_c_sq}``.
    """
    if not camera_estimates:
        return {}
    cam_ids = sorted(camera_estimates)
    betas = np.array([float(camera_estimates[c][0]) for c in cam_ids], dtype=np.float64)
    sigmas = np.array([max(1e-8, float(camera_estimates[c][1])) for c in cam_ids], dtype=np.float64)
    precisions = 1.0 / sigmas
    site_mean = float(np.sum(precisions * betas) / np.sum(precisions))

    if len(cam_ids) < 2:
        c0 = cam_ids[0]
        return {
            c0: {
                "raw": round(float(betas[0]), 6),
                "shrunk": round(float(betas[0]), 6),
                "B_c": 0.0,
                "sigma_sq": round(float(sigmas[0]), 6),
                "site_mean": round(site_mean, 6),
            }
        }

    # Heteroscedastic DerSimonian-Laird Empirical-Bayes between-camera variance tau_site^2
    w_sum = float(np.sum(precisions))
    denom_dl = w_sum - float(np.sum(precisions * precisions)) / max(w_sum, 1e-12)
    cochran_q = float(np.sum(precisions * ((betas - site_mean) ** 2)))
    if denom_dl > 1e-12:
        tau_site_sq = max(0.0, (cochran_q - float(len(cam_ids) - 1)) / denom_dl)
    else:
        tau_site_sq = 0.0

    out: dict[int, dict[str, float]] = {}
    for idx, cid in enumerate(cam_ids):
        sc2 = float(sigmas[idx])
        denom = sc2 + tau_site_sq
        b_c = float(sc2 / denom) if denom > 0.0 else 1.0
        b_c = min(1.0, max(0.0, b_c))
        shrunk = (1.0 - b_c) * float(betas[idx]) + b_c * site_mean
        out[cid] = {
            "raw": round(float(betas[idx]), 6),
            "shrunk": round(float(shrunk), 6),
            "B_c": round(b_c, 6),
            "sigma_sq": round(sc2, 6),
            "site_mean": round(site_mean, 6),
        }
    return out


def fit_debiased_irls(
    pattern: str,
    observations: Sequence[PropensityObservation],
    *,
    kind: str = "full",
    ridge_lambda: float = 1.0,
    alpha_target: float = 0.05,
    require_cuda: bool = False,
) -> DebiasedFitResult:
    """Fit Horvitz-Thompson inverse-propensity weighted Platt or Full logistic model."""
    if pattern not in catalog.PATTERNS:
        raise ValueError(f"unknown pattern {pattern!r}")
    if kind not in {"platt", "full"}:
        raise ValueError(f"kind must be 'platt' or 'full', got {kind!r}")
    if not observations:
        raise ValueError("observations must not be empty")

    spec = catalog.PATTERNS[pattern]
    names = tuple(spec.priors.keys())
    cleaned_obs: list[PropensityObservation] = []
    for obs in observations:
        clean_f = validate_allowlisted_features(obs.features)
        cleaned_obs.append(
            PropensityObservation(
                features=clean_f,
                label=1 if int(obs.label) == 1 else 0,
                role_weight=float(obs.role_weight),
                propensity=clamp_propensity(obs.propensity),
                camera_id=obs.camera_id,
            )
        )

    y = np.array([o.label for o in cleaned_obs], dtype=np.float64)
    ht_w = np.array([o.ht_weight for o in cleaned_obs], dtype=np.float64)

    if kind == "platt":
        z_prior = np.array([_logit_prior_clean(pattern, o.features) for o in cleaned_obs], dtype=np.float64)
        x_platt = np.column_stack([z_prior, np.ones(len(cleaned_obs), dtype=np.float64)])
        w_platt, h_inv_platt = solve_ht_irls(
            x_platt,
            y,
            ht_w,
            np.array([1.0, 0.0], dtype=np.float64),
            np.array([0.01, 0.01], dtype=np.float64),
            require_cuda=require_cuda,
        )
        scale = float(w_platt[0])
        bias = float(w_platt[1])
        weights_dict = None
        # Project 2x2 Platt covariance (scale, bias) onto (d+1)x(d+1) feature+intercept space:
        # eta(z) = scale * (w_prior^T z + b_prior) + bias => J = [[w_prior, 0], [b_prior, 1]]
        w_prior_vec = np.array([spec.priors[n].weight for n in names], dtype=np.float64)
        jac = np.zeros((len(names) + 1, 2), dtype=np.float64)
        jac[: len(names), 0] = w_prior_vec
        jac[len(names), 0] = float(spec.bias)
        jac[len(names), 1] = 1.0
        h_inv_feat = jac @ h_inv_platt @ jac.T + np.eye(len(names) + 1, dtype=np.float64) * 1e-4
        eta_all = scale * z_prior + bias
    else:
        rows = [_standardized_vec(pattern, o.features) for o in cleaned_obs]
        x_full = np.column_stack([np.vstack(rows), np.ones(len(rows), dtype=np.float64)])
        w0 = np.array([spec.priors[n].weight for n in names] + [spec.bias], dtype=np.float64)
        pen = np.array([float(ridge_lambda)] * len(names) + [1e-6], dtype=np.float64)
        w_full, h_inv_feat = solve_ht_irls(x_full, y, ht_w, w0, pen, require_cuda=require_cuda)
        weights_dict = {n: float(v) for n, v in zip(names, w_full[:-1], strict=True)}
        bias = float(w_full[-1])
        scale = 1.0
        eta_all = x_full @ w_full

    # Estimate per-camera intercept offsets and shrink via James-Stein
    p_all = 1.0 / (1.0 + np.exp(-np.clip(eta_all, -30.0, 30.0)))
    cam_groups: dict[int, list[int]] = {}
    for idx, obs in enumerate(cleaned_obs):
        if obs.camera_id is not None:
            cam_groups.setdefault(int(obs.camera_id), []).append(idx)
    cam_raw: dict[int, tuple[float, float]] = {}
    for cid, idxs in cam_groups.items():
        fisher = float(np.sum(ht_w[idxs] * p_all[idxs] * (1.0 - p_all[idxs]))) + 0.25
        score = float(np.sum(ht_w[idxs] * (y[idxs] - p_all[idxs])))
        cam_raw[cid] = (score / fisher, 1.0 / fisher)
    shrunk_cameras = james_stein_camera_intercepts(cam_raw)

    # Propensity-weighted null nonconformity quantiles for conformal warm-start
    neg_mask = y == 0
    neg_etas = eta_all[neg_mask] if np.any(neg_mask) else np.array([float(spec.bias)], dtype=np.float64)
    neg_weights = ht_w[neg_mask] if np.any(neg_mask) else np.array([1.0], dtype=np.float64)
    order = np.argsort(neg_etas)
    sorted_etas = neg_etas[order]
    cdf = np.cumsum(neg_weights[order]) / max(float(np.sum(neg_weights)), 1e-9)
    q95_idx = min(len(sorted_etas) - 1, int(np.searchsorted(cdf, 1.0 - alpha_target)))
    q95_logit = float(sorted_etas[q95_idx])
    p0_est = float(min(0.75, max(0.03, 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, q95_logit)))))))

    conformal_q_json = {
        "alpha_target": round(float(alpha_target), 4),
        "null_quantile_logit": round(q95_logit, 5),
        "p0": round(p0_est, 5),
        "regimes": {
            r: {"quantile_logit": round(q95_logit, 5), "p0": round(p0_est, 5)} for r in SCENE_REGIMES
        },
    }
    eprocess_cfg_json = {
        "alpha_target": round(float(alpha_target), 4),
        "tau_0": 0.10,
        "lambda_max": 0.85,
        "e_floor": 0.05,
        "p0": round(p0_est, 5),
        "camera_intercepts": {str(k): v for k, v in shrunk_cameras.items()},
    }

    return DebiasedFitResult(
        kind=kind,
        weights=weights_dict,
        bias=bias,
        scale=scale,
        hessian_inv=h_inv_feat,
        hessian_diag_json=serialize_hessian_inv(names, h_inv_feat),
        conformal_q_json=conformal_q_json,
        eprocess_cfg_json=eprocess_cfg_json,
    )


def benjamini_hochberg_fdr(
    p_values: Mapping[int, float],
    *,
    q_fdr: float = DEFAULT_FDR_Q,
) -> dict[int, dict[str, float | bool | int]]:
    """Benjamini-Hochberg step-up FDR control across ``M`` eligible cameras.

    Orders ``p_{(1)} <= ... <= p_{(M)}``, finds largest ``k`` with
    ``p_{(k)} <= (k / M) * q_fdr``, and computes monotone BH-adjusted q-values.
    """
    if not (0.0 < q_fdr < 1.0):
        raise ValueError("q_fdr must be in (0, 1)")
    m = len(p_values)
    if m == 0:
        return {}

    ranked = sorted(((int(cid), min(1.0, max(0.0, float(p)))) for cid, p in p_values.items()), key=lambda kv: (kv[1], kv[0]))
    q_adj = [1.0] * m
    running_min = 1.0
    max_k = 0
    for rev_idx in range(m - 1, -1, -1):
        rank_1based = rev_idx + 1
        _cid, p_val = ranked[rev_idx]
        crit = (rank_1based / m) * q_fdr
        if p_val <= crit and max_k == 0:
            max_k = rank_1based
        running_min = min(running_min, (m / rank_1based) * p_val)
        q_adj[rev_idx] = min(1.0, running_min)

    out: dict[int, dict[str, float | bool | int]] = {}
    for idx, (cid, p_val) in enumerate(ranked):
        rank_1based = idx + 1
        out[cid] = {
            "rank": rank_1based,
            "p": round(p_val, 6),
            "q_value": round(q_adj[idx], 6),
            "bh_threshold": round((rank_1based / m) * q_fdr, 6),
            "flag": bool(rank_1based <= max_k),
        }
    return out


def empirical_bernstein_precision_bounds(
    tp: int,
    fp: int,
    *,
    delta: float = 0.05,
) -> tuple[float, float]:
    """Maurer & Pontil (2009) Empirical-Bernstein ``(1 - delta)`` precision interval."""
    n = int(tp) + int(fp)
    if n <= 0:
        return (0.0, 1.0)
    mean = float(tp) / float(n)
    if n < 2:
        return (0.0, 1.0)
    sample_var = (float(n) / float(n - 1)) * mean * (1.0 - mean)
    log_term = math.log(4.0 / max(1e-9, min(0.999, float(delta))))
    radius = math.sqrt((2.0 * sample_var * log_term) / float(n)) + (7.0 * log_term) / (3.0 * float(n - 1))
    return (max(0.0, mean - radius), min(1.0, mean + radius))
