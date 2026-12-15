"""Rigorous statistical, security, privacy, DB migration, relay, and API tests for E2:
Anytime-Valid E-Process Sequential Risk & Adaptive Conformal Uncertainty Engine.
"""

from __future__ import annotations

import ast
import json
import math
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import SentinelConfig
from sentinel.inference.gpu import GPUUnavailableError
from sentinel.inference.live import MAX_PACKET_BYTES, TrackView, build_perception_packet, encode_packet
from sentinel.main import app
from sentinel.migrations.runner import run_migrations
from sentinel.models.alert import Alert
from sentinel.models.audit import AuditLog
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternCameraSettings,
    PatternEvent,
    PatternFeedback,
)
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.patterns import calibration as cal
from sentinel.patterns import catalog, sampling
from sentinel.patterns.pose import PoseEngine, PoseWorker
from sentinel.patterns.scoring import EventGate, SequentialRiskGate, score_pattern
from sentinel.patterns.settings import CalibrationParams, EffectivePatternSettings
from sentinel.patterns.stage import (
    RISK_CAMERA_TTL_S,
    PatternStage,
    risk_camera_key,
    skeleton_entry,
)
from sentinel.risk import (
    ENET_FEATURES,
    ENET_OPSET_VERSION,
    ENET_PATTERNS,
    ENET_WINDOW_T,
    ContinuousTimeEProcess,
    CudaUncertaintyProjector,
    ENetManifestError,
    EProcessConfig,
    ObservationUncertainty,
    PropensityObservation,
    RegimeAdaptiveConformal,
    benjamini_hochberg_fdr,
    classify_scene_regime,
    empirical_bernstein_precision_bounds,
    fit_debiased_irls,
    james_stein_camera_intercepts,
    simulate_eprocess_batch,
    standardize_allowlist_window,
    tilt_center_log_mgf,
    validate_allowlisted_features,
    verify_enet_model,
    write_enet_manifest,
)
from sentinel.services.live_relay import sanitize_packet
from sentinel.utils.security import hash_password

REPO_ROOT = Path(__file__).resolve().parent.parent
RISK_FILES = [
    *sorted((REPO_ROOT / "sentinel" / "risk").glob("*.py")),
    REPO_ROOT / "sentinel" / "api" / "risk.py",
    REPO_ROOT / "scripts" / "train_enet_conformal.py",
]


def test_ast_zero_face_imports_allowlist_enforcement_and_no_banned_words():
    """AST proof: zero imports from sentinel.faces.* or live_identity across risk files."""
    for py_path in RISK_FILES:
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("sentinel.faces"), (
                        f"{py_path.name} imports forbidden {alias.name}"
                    )
                    assert alias.name != "sentinel.services.live_identity"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("sentinel.faces"), (
                    f"{py_path.name} imports from forbidden {node.module}"
                )
                assert node.module != "sentinel.services.live_identity"
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "faces:resolved" not in node.value, (
                    f"{py_path.name} contains forbidden faces:resolved reference"
                )

    for forbidden_key in ("track_id", "identity_id", "face_embedding", "bbox_x1", "person_name"):
        with pytest.raises(ValueError, match="not allowlisted"):
            validate_allowlisted_features({forbidden_key: 1.0})
        with pytest.raises(ValueError, match="not allowlisted"):
            standardize_allowlist_window([{forbidden_key: 1.0}])

    with pytest.raises(ValueError, match="not finite"):
        validate_allowlisted_features({"approach_speed": float("nan")})


def test_laplace_epistemic_and_kinematic_probit_attenuation_exact_math(monkeypatch):
    """Verify exact closed-form sigma_ale^2, sigma_epi^2, eta_eff, OOD abstention, and require_cuda."""
    projector = CudaUncertaintyProjector(require_cuda=False, tau_ood=1.10)
    features = {
        "approach_speed": 1.65,
        "min_distance": 0.46,
        "motion_zscore": 1.80,
    }
    cal_full = CalibrationParams(
        calibration_id=7,
        kind="full",
        bias=-1.75,
        scale=1.10,
        weights={"approach_speed": 1.80, "min_distance": -1.40, "motion_zscore": 0.65},
    )
    # 4x4 PSD inverse Hessian for (3 features + 1 intercept)
    a_mat = np.array(
        [
            [0.20, 0.03, 0.00, 0.01],
            [0.03, 0.25, -0.02, 0.00],
            [0.00, -0.02, 0.18, 0.02],
            [0.01, 0.00, 0.02, 0.15],
        ],
        dtype=np.float64,
    )
    h_inv = a_mat @ a_mat.T
    obs = ObservationUncertainty(
        feature_variances={"approach_speed": 0.09, "min_distance": 0.04, "motion_zscore": 0.16}
    )
    res = projector.evaluate("rapid_approach", features, calibration=cal_full, hessian_inv=h_inv, observation=obs)

    spec = catalog.PATTERNS["rapid_approach"]
    z = np.array(
        [(features[k] - spec.priors[k].mean) / spec.priors[k].std for k in spec.priors],
        dtype=np.float64,
    )
    w_eff = 1.10 * np.array([1.80, -1.40, 0.65], dtype=np.float64)
    b_eff = 1.10 * (-1.75)
    sigma_obs = np.array([0.09, 0.04, 0.16], dtype=np.float64)
    expected_ale_sq = float(np.sum((w_eff ** 2) * sigma_obs))
    z_tilde = np.append(z, 1.0)
    expected_epi_sq = float(z_tilde @ h_inv @ z_tilde)
    expected_raw = float(w_eff @ z + b_eff)
    expected_eta = expected_raw / math.sqrt(1.0 + (math.pi / 8.0) * (expected_ale_sq + expected_epi_sq))

    assert res.sigma_ale_sq == pytest.approx(expected_ale_sq, rel=1e-5)
    assert res.sigma_epi_sq == pytest.approx(expected_epi_sq, rel=1e-5)
    assert res.raw_logit == pytest.approx(expected_raw, rel=1e-5)
    assert res.eta_eff == pytest.approx(expected_eta, rel=1e-5)
    assert abs(res.eta_eff) < abs(res.raw_logit)
    assert not res.ood_abstain

    # Severe epistemic covariance triggers OOD auto-abstention
    severe_h_inv = np.eye(4, dtype=np.float64) * 0.90
    res_ood = projector.evaluate("rapid_approach", features, hessian_inv=severe_h_inv)
    assert res_ood.sigma_epi > 1.10
    assert res_ood.ood_abstain is True

    # require_cuda=True strictly enforces require_gpu() and raises GPUUnavailableError if CUDA is absent
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    with pytest.raises(GPUUnavailableError):
        CudaUncertaintyProjector(require_cuda=True)


def test_villes_inequality_10000_trajectory_monte_carlo_under_variable_fps():
    """10,000-trajectory Monte Carlo proof of Ville's supermartingale bound across variable FPS."""
    rng = np.random.default_rng(20261215)
    n_traj = 10_000
    n_steps = 160
    p0 = 0.18

    # Exact boundary null H_0: E[p_hat_s | F_{s-1}] == p_0 with Beta distribution & variable dt in [0.033, 0.40] s
    beta_a = 1.6
    beta_b = beta_a * (1.0 - p0) / p0
    p_hat_mat = rng.beta(beta_a, beta_b, size=(n_traj, n_steps))
    dt_mat = rng.uniform(0.033, 0.40, size=(n_traj, n_steps))

    # 1. Verify exact bit-level parity between scalar ContinuousTimeEProcess.observe and batch simulator
    cfg = EProcessConfig(alpha_target=0.05, p0_default=p0)
    scalar_ep = ContinuousTimeEProcess(cfg)
    t_clock = 100.0
    scalar_max_l = 0.0
    scalar_fired = False
    for step_idx in range(n_steps):
        if step_idx > 0:
            t_clock += float(dt_mat[0, step_idx])
        # Match first-step dt_mat[0, 0] by seeding last_ts on step 0
        if step_idx == 0:
            scalar_ep.observe("traj0", p0, capture_ts=t_clock - float(dt_mat[0, 0]), max_gap_s=0.50, alpha_t=0.05, p0=p0)
        st = scalar_ep.observe("traj0", float(p_hat_mat[0, step_idx]), capture_ts=t_clock, max_gap_s=0.50, alpha_t=0.05, p0=p0)
        scalar_max_l = max(scalar_max_l, st.log_e)
        scalar_fired = scalar_fired or st.fired

    batch_fired, batch_max_l = simulate_eprocess_batch(
        p_hat_mat[:1], dt_mat[:1], p0=p0, alpha=0.05, max_gap_s=0.50, config=cfg
    )
    assert float(batch_max_l[0]) == pytest.approx(scalar_max_l, abs=1e-11)
    assert bool(batch_fired[0]) == scalar_fired

    # 2. Prove Ville's inequality across 10,000 trajectories for alpha in {0.02, 0.05, 0.10}
    for alpha in (0.02, 0.05, 0.10):
        ever_fired, _max_l = simulate_eprocess_batch(
            p_hat_mat, dt_mat, p0=p0, alpha=alpha, max_gap_s=0.50
        )
        empirical_fpr = float(np.mean(ever_fired))
        assert empirical_fpr <= alpha + 0.005, (
            f"Ville's inequality violated at alpha={alpha}: FPR={empirical_fpr:.4f}"
        )

    # 3. Verify log-MGF tilt-centering guarantees E_{H0}[tilde_e_enet] <= 1.0
    raw_null_residuals = np.clip(rng.normal(0.35, 0.55, size=4096), -1.5, 1.5)
    cal_slice = raw_null_residuals[:512]
    eval_slice = raw_null_residuals[512:]
    tilted_e = tilt_center_log_mgf(eval_slice, manifest_log_z=0.0, null_residuals=cal_slice, delta_bound=1.5)
    assert float(np.mean(tilted_e)) <= 1.0


def test_high_impulse_latency_reduction_ge_35_percent_and_occlusion_resilience():
    """High-impulse fall & contact strike fire >= 35% faster than fixed persistence_ms and survive 1-frame dips."""
    fps = 15.0
    dt = 1.0 / fps
    grp = frozenset({1, 2})

    # Case A: Contact impulse (persistence_ms = 300 ms -> EventGate needs 5 intervals = 333.3 ms)
    legacy_gate = EventGate(cooldown_s=30.0)
    seq_gate = SequentialRiskGate(cooldown_s=30.0)

    calm_features = {
        "wrist_peak_speed": 0.8,
        "wrist_peak_accel": 6.0,
        "reaction_impulse": 0.05,
        "limb_energy_asymmetry": 0.1,
        "overlap_low_velocity_s": 0.4,
        "min_distance": 1.6,
    }
    impulse_features = {
        "wrist_peak_speed": 7.5,
        "wrist_peak_accel": 75.0,
        "reaction_impulse": 1.85,
        "limb_energy_asymmetry": 0.92,
        "overlap_low_velocity_s": 0.0,
        "min_distance": 0.30,
    }

    t = 100.0
    for _ in range(25):
        calm_res = score_pattern("contact_impulse", calm_features)
        legacy_gate.observe(calm_res, group=grp, capture_ts=t, stage="alert", shadow=False, max_gap_s=0.45)
        seq_gate.observe(calm_res, group=grp, capture_ts=t, stage="alert", shadow=False, max_gap_s=0.45)
        t += dt

    onset_ts = t
    legacy_fire_s: float | None = None
    seq_fire_s: float | None = None
    for step in range(15):
        cur_ts = onset_ts + step * dt
        imp_res = score_pattern("contact_impulse", impulse_features)
        if legacy_fire_s is None and legacy_gate.observe(
            imp_res, group=grp, capture_ts=cur_ts, stage="alert", shadow=False, max_gap_s=0.45
        ).fire:
            legacy_fire_s = cur_ts - onset_ts
        if seq_fire_s is None and seq_gate.observe(
            imp_res, group=grp, capture_ts=cur_ts, stage="alert", shadow=False, max_gap_s=0.45
        ).fire:
            seq_fire_s = cur_ts - onset_ts

    assert legacy_fire_s is not None and seq_fire_s is not None
    reduction_contact = (legacy_fire_s - seq_fire_s) / legacy_fire_s
    assert reduction_contact >= 0.35, (
        f"Expected >= 35% latency reduction on contact_impulse, got {reduction_contact:.2%} "
        f"({seq_fire_s*1000:.1f}ms vs {legacy_fire_s*1000:.1f}ms)"
    )

    # Case B: Sudden person_down fall + 1-frame occlusion dip at step 1
    fall_group = frozenset({7})
    legacy_fall = EventGate(cooldown_s=30.0)
    seq_fall = SequentialRiskGate(cooldown_s=30.0)
    fall_high = score_pattern(
        "person_down",
        {"hip_descent_speed": 1.9, "post_fall_stillness_s": 4.2, "aspect_change": 0.95},
    )
    occlusion_dip = score_pattern(
        "person_down",
        {"hip_descent_speed": 0.35, "post_fall_stillness_s": 0.8, "aspect_change": 0.25},
    )
    assert fall_high.over and not occlusion_dip.over

    t0 = 200.0
    leg_occ_s: float | None = None
    seq_occ_s: float | None = None
    for step in range(12):
        cur_ts = t0 + step * dt
        sample_res = occlusion_dip if step == 1 else fall_high
        if leg_occ_s is None and legacy_fall.observe(
            sample_res, group=fall_group, capture_ts=cur_ts, stage="welfare", shadow=False, max_gap_s=0.45
        ).fire:
            leg_occ_s = cur_ts - t0
        if seq_occ_s is None and seq_fall.observe(
            sample_res, group=fall_group, capture_ts=cur_ts, stage="welfare", shadow=False, max_gap_s=0.45
        ).fire:
            seq_occ_s = cur_ts - t0

    assert leg_occ_s is not None and seq_occ_s is not None
    assert (leg_occ_s - seq_occ_s) / leg_occ_s >= 0.35


def test_aci_distribution_shift_recovers_coverage_within_50_steps():
    """Regime-stratified ACI recovers ~95% coverage within 50 steps after an abrupt regime shift."""
    rng = np.random.default_rng(777)
    aci = RegimeAdaptiveConformal(alpha_target=0.05, gamma=0.005, buffer_size=128)
    shifted_regime = "dense_crowd:night_low_fps"
    untouched_regime = "low_crowd:day"

    # Pre-shift warm-up: background logits ~ N(-2.2, 0.40^2)
    for _ in range(128):
        aci.observe(float(rng.normal(-2.2, 0.40)), regime=shifted_regime, is_null_sample=True)
        aci.observe(float(rng.normal(-2.2, 0.40)), regime=untouched_regime, is_null_sample=True)

    pre_shift_q = aci.quantile_threshold(shifted_regime)
    untouched_alpha_before = aci.alpha_for(untouched_regime)

    # Abrupt +1.8 sigma background shift: N(-1.3, 0.40^2)
    shifted_stream = rng.normal(-1.3, 0.40, size=150)
    static_errors = float(np.mean(shifted_stream[50:] > pre_shift_q))
    assert static_errors > 0.30  # Static conformal quantile fails badly (>30% false alerts)

    decisions = [
        aci.observe(float(val), regime=shifted_regime, is_null_sample=True)
        for val in shifted_stream
    ]
    # Within the first 50 steps, alpha_t tightens and quantile threshold adapts upward;
    # miscoverage after step 50 recovers close to alpha_target = 0.05!
    post_50_errors = float(np.mean([1.0 if d.conformal_alert else 0.0 for d in decisions[50:]]))
    assert post_50_errors <= 0.08, f"ACI did not recover within 50 steps: post-50 miscoverage={post_50_errors:.3f}"
    # Regime isolation: untouched regime alpha is completely unchanged
    assert aci.alpha_for(untouched_regime) == pytest.approx(untouched_alpha_before)
    assert classify_scene_regime(person_count=8, effective_fps=5.0, min_fps=8.0) == "dense_crowd:night_low_fps"
    assert classify_scene_regime(person_count=2, effective_fps=15.0, min_fps=8.0) == "low_crowd:day"


def test_horvitz_thompson_irls_unbiasedness_under_10_to_1_mnar_and_james_stein():
    """HT inverse-propensity IRLS eliminates 10:1 MNAR selection bias and shrinks noisy camera intercepts."""
    rng = np.random.default_rng(31415)
    spec = catalog.PATTERNS["rapid_approach"]
    names = list(spec.priors)

    # True population parameters in standardized space: w* = [1.7, -1.3, 0.6], b* = -2.1
    true_w = np.array([1.70, -1.30, 0.60], dtype=np.float64)
    true_b = -2.10
    n_pop = 3500
    z_pop = rng.normal(0.0, 1.0, size=(n_pop, 3))
    logits_pop = z_pop @ true_w + true_b
    probs_pop = 1.0 / (1.0 + np.exp(-logits_pop))
    y_pop = rng.binomial(1, probs_pop)

    # 10:1 MNAR observation mechanism: high-activity events (z[:, 0] > 0.6 or y == 1) observed at pi = 1.0,
    # quiet background negatives observed with probability pi = 0.10!
    naive_obs: list[PropensityObservation] = []
    ht_obs: list[PropensityObservation] = []
    for i in range(n_pop):
        high_activity = bool(z_pop[i, 0] > 0.6 or y_pop[i] == 1)
        pi_i = 1.0 if high_activity else 0.10
        if rng.random() <= pi_i:
            feat_dict = {
                names[j]: float(spec.priors[names[j]].mean + z_pop[i, j] * spec.priors[names[j]].std)
                for j in range(3)
            }
            cam_id = 1 if (i % 5 != 0) else 2
            naive_obs.append(PropensityObservation(feat_dict, int(y_pop[i]), propensity=1.0, camera_id=cam_id))
            ht_obs.append(PropensityObservation(feat_dict, int(y_pop[i]), propensity=pi_i, camera_id=cam_id))

    naive_fit = fit_debiased_irls("rapid_approach", naive_obs, kind="full", ridge_lambda=0.05)
    ht_fit = fit_debiased_irls("rapid_approach", ht_obs, kind="full", ridge_lambda=0.05)

    naive_bias_err = abs(naive_fit.bias - true_b)
    ht_bias_err = abs(ht_fit.bias - true_b)
    assert naive_bias_err > 0.65, f"Expected substantial MNAR bias without HT weights, got {naive_bias_err:.3f}"
    assert ht_bias_err < 0.22, f"HT-weighted IRLS failed to recover true intercept: err={ht_bias_err:.3f}"
    for j, name in enumerate(names):
        assert abs(ht_fit.weights[name] - true_w[j]) < 0.25

    assert len(ht_fit.hessian_diag_json["diag"]) == 4
    assert all(d > 0.0 for d in ht_fit.hessian_diag_json["diag"])

    # James-Stein shrinkage: noisy sparse camera (sigma_sq = 1.50) shrinks much more than dense cameras (sigma_sq = 0.02)
    shrunk = james_stein_camera_intercepts({1: (-0.40, 0.02), 2: (0.40, 0.02), 3: (1.60, 1.50)})
    assert shrunk[3]["B_c"] > 0.70
    assert shrunk[1]["B_c"] < 0.25
    assert abs(shrunk[3]["shrunk"] - shrunk[3]["site_mean"]) < 0.3 * abs(shrunk[3]["raw"] - shrunk[3]["site_mean"])


def test_16_camera_benjamini_hochberg_fdr_and_empirical_bernstein_bounds():
    """Across a 16-camera site, BH step-up controls FDR <= 0.05 while unadjusted Poisson inflates FWER."""
    rng = np.random.default_rng(2026)
    n_trials = 400
    n_cams = 16
    hours = 48.0
    rate_per_hour = 0.25  # expected 12 alerts per camera

    unadjusted_false_sites = 0
    bh_false_sites = 0
    for _ in range(n_trials):
        counts = rng.poisson(rate_per_hour * hours, size=n_cams)
        exposure = {cid + 1: (int(counts[cid]), hours) for cid in range(n_cams)}
        flags = cal.fairness_flags(exposure, alpha=0.05)
        if any(flags[cid]["p"] < 0.05 for cid in flags):
            unadjusted_false_sites += 1
        if any(flags[cid]["flag"] for cid in flags):
            bh_false_sites += 1

    unadj_fwer = unadjusted_false_sites / n_trials
    bh_fwer = bh_false_sites / n_trials
    assert unadj_fwer > 0.40  # Unadjusted 16-camera testing flags >40% of balanced sites!
    assert bh_fwer <= 0.065, f"BH step-up exceeded global null FDR bound: {bh_fwer:.4f}"

    # Inject one genuinely faulty camera (3.5x rate) among 16 cameras -> BH flags it cleanly
    outlier_exposure = {cid: (12, 48.0) for cid in range(1, 17)}
    outlier_exposure[9] = (44, 48.0)
    outlier_flags = cal.fairness_flags(outlier_exposure, alpha=0.05)
    assert outlier_flags[9]["flag"] is True
    assert sum(1 for v in outlier_flags.values() if v["flag"]) == 1
    assert benjamini_hochberg_fdr({}) == {}

    # Empirical-Bernstein precision intervals tighten monotonically with sample count
    low_20, high_20 = empirical_bernstein_precision_bounds(14, 6, delta=0.05)
    low_200, high_200 = empirical_bernstein_precision_bounds(140, 60, delta=0.05)
    assert 0.0 <= low_20 < 0.70 < high_20 <= 1.0
    assert (high_200 - low_200) < (high_20 - low_20)


def test_onnx_fp16_serializer_zero_shape_ops_and_manifest_tamper_detection(tmp_path):
    """Verify opset-18 FP16 ONNX serializer uses zero host int64 shape ops and SHA-256 manifest catches tampering."""
    from scripts.train_enet_conformal import TemporalENetMLP, serialize_enet_fp16_onnx

    torch.manual_seed(99)
    model = TemporalENetMLP()
    onnx_bytes = serialize_enet_fp16_onnx(model)
    onnx_path = tmp_path / "enet_fp16.onnx"
    onnx_path.write_bytes(onnx_bytes)

    manifest = write_enet_manifest(
        onnx_path,
        null_mgf_log_z={pat: 0.12 for pat in ENET_PATTERNS},
    )
    assert manifest.opset_version == ENET_OPSET_VERSION
    assert manifest.window_t == ENET_WINDOW_T
    assert manifest.features == ENET_FEATURES
    verified = verify_enet_model(onnx_path)
    assert verified.sha256 == manifest.sha256

    # Parse raw Protobuf wire format to prove zero Shape/Gather/Concat/Reshape/Cast ops exist in the graph
    def _read_varint(buf: bytes, idx: int) -> tuple[int, int]:
        val = shift = 0
        while True:
            b = buf[idx]
            idx += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val, idx
            shift += 7

    def _fields(buf: bytes) -> list[tuple[int, int, int | bytes]]:
        idx = 0
        out: list[tuple[int, int, int | bytes]] = []
        while idx < len(buf):
            tag, idx = _read_varint(buf, idx)
            fn, wt = tag >> 3, tag & 7
            if wt == 0:
                v, idx = _read_varint(buf, idx)
                out.append((fn, wt, v))
            elif wt == 2:
                ln, idx = _read_varint(buf, idx)
                out.append((fn, wt, buf[idx : idx + ln]))
                idx += ln
            else:
                raise AssertionError(f"Unexpected wire type {wt}")
        return out

    model_fields = _fields(onnx_bytes)
    graph_bytes = next(v for fn, _wt, v in model_fields if fn == 7 and isinstance(v, bytes))
    opset_bytes = next(v for fn, _wt, v in model_fields if fn == 8 and isinstance(v, bytes))
    opset_ver = next(v for fn, _wt, v in _fields(opset_bytes) if fn == 2)
    assert opset_ver == 18

    graph_fields = _fields(graph_bytes)
    op_types = []
    for fn, _wt, node_buf in graph_fields:
        if fn == 1 and isinstance(node_buf, bytes):
            op = next(v.decode() for nfn, _nwt, v in _fields(node_buf) if nfn == 4 and isinstance(v, bytes))
            op_types.append(op)
    assert set(op_types) <= {"MatMul", "Add", "Relu", "Tanh", "Mul"}
    assert len(op_types) == 16

    # Flip 1 byte in enet_fp16.onnx -> verify_enet_model raises ENetManifestError
    tampered = bytearray(onnx_bytes)
    tampered[-1] ^= 0x01
    onnx_path.write_bytes(bytes(tampered))
    with pytest.raises(ENetManifestError, match="SHA-256 mismatch"):
        verify_enet_model(onnx_path)


@pytest.mark.asyncio
async def test_migration_014_stage_transient_redis_live_relay_rk_and_risk_api_rbac(tmp_path, monkeypatch):
    """End-to-end verification of migration 014, transient Redis VoI telemetry, live_relay rk stripping, and RBAC."""
    monkeypatch.setenv("SENTINEL_MASTER_KEY", secrets.token_hex(32))
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(tmp_path / "clips"))
    monkeypatch.setenv("SENTINEL_STORAGE__LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("SENTINEL_STORAGE__MODELS_DIR", str(tmp_path / "models"))

    db_path = tmp_path / "risk_e2e.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await run_migrations(engine)

    # 1. Verify Migration 014 columns exist in SQLite schema
    async with engine.connect() as conn:
        cal_cols = {r[1] for r in (await conn.exec_driver_sql("PRAGMA table_info(pattern_calibrations)")).fetchall()}
        samp_cols = {r[1] for r in (await conn.exec_driver_sql("PRAGMA table_info(pattern_feature_samples)")).fetchall()}
        ev_cols = {r[1] for r in (await conn.exec_driver_sql("PRAGMA table_info(pattern_events)")).fetchall()}
        assert {"hessian_diag_json", "conformal_q_json", "eprocess_cfg_json"} <= cal_cols
        assert "sampling_propensity" in samp_cols
        assert {"e_value", "conformal_p", "epistemic_sd"} <= ev_cols

    # 2. Seed multi-owner tenant + cross-tenant camera/site using dynamic random tokens
    users: dict[str, User] = {}
    ids: dict[str, int] = {}
    pw_hash = hash_password(secrets.token_urlsafe(24))
    async for session in get_session(engine):
        t1 = Tenant(name="SiteOne", slug="site-one")
        t2 = Tenant(name="SiteTwo", slug="site-two")
        session.add_all([t1, t2])
        await session.flush()

        owner1 = User(tenant_id=t1.id, email="o1@s1.test", password_hash=pw_hash, role="owner", is_active=True)
        owner2 = User(tenant_id=t1.id, email="o2@s1.test", password_hash=pw_hash, role="owner", is_active=True)
        admin1 = User(tenant_id=t1.id, email="a1@s1.test", password_hash=pw_hash, role="admin", is_active=True)
        viewer1 = User(tenant_id=t1.id, email="v1@s1.test", password_hash=pw_hash, role="viewer", is_active=True)
        other_owner = User(tenant_id=t2.id, email="o1@s2.test", password_hash=pw_hash, role="owner", is_active=True)
        session.add_all([owner1, owner2, admin1, viewer1, other_owner])
        await session.flush()

        site1 = Site(tenant_id=t1.id, name="Main Plaza", country="US", region="FL", site_type="retail")
        site2 = Site(tenant_id=t2.id, name="Other Plaza", country="US", region="TX", site_type="retail")
        session.add_all([site1, site2])
        await session.flush()

        cam_live = Camera(
            tenant_id=t1.id, site_id=site1.id, name="North Gate", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/live", audience="public_facing", is_enabled=True,
        )
        cam_shadow = Camera(
            tenant_id=t1.id, site_id=site1.id, name="Shadow Wing", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/shadow", audience="public_facing", is_enabled=True,
        )
        cam_other = Camera(
            tenant_id=t2.id, site_id=site2.id, name="Foreign Cam", source_type="rtsp",
            source_uri="rtsp://127.0.0.1/foreign", audience="public_facing", is_enabled=True,
        )
        session.add_all([cam_live, cam_shadow, cam_other])
        await session.flush()

        old_anchor = datetime.now(timezone.utc) - timedelta(days=3)
        session.add(
            PatternCameraSettings(
                camera_id=cam_live.id, tenant_id=t1.id, enabled=True, shadow=False, updated_at=old_anchor,
            )
        )
        session.add(
            PatternCameraSettings(
                camera_id=cam_shadow.id, tenant_id=t1.id, enabled=True, shadow=True, updated_at=old_anchor,
            )
        )

        # Seed 34 labeled events across cam_live & cam_shadow + propensity-tagged samples
        for idx in range(34):
            is_pos = idx < 14
            al = Alert(
                tenant_id=t1.id,
                camera_id=cam_live.id if idx % 2 == 0 else cam_shadow.id,
                alert_type="pattern:rapid_approach",
                severity="low",
                confidence=0.82,
            )
            session.add(al)
            await session.flush()
            ev = PatternEvent(
                tenant_id=t1.id,
                camera_id=al.camera_id,
                alert_id=al.id,
                source_msg_id=f"c{idx:031x}",
                pattern="rapid_approach",
                stage="early_warning",
                severity="low",
                score=0.86 if is_pos else 0.72,
                threshold=0.70,
                calibrated=False,
                shadow=False,
                delayed=False,
                signals_json=[],
                features_json={
                    "approach_speed": 2.4 if is_pos else 0.45,
                    "min_distance": 0.40 if is_pos else 1.85,
                    "motion_zscore": 1.6 if is_pos else 0.1,
                },
                group_size=2,
                effective_fps=15.0,
                model=catalog.MODEL_ID,
                scorer_version=catalog.SCORER_VERSION,
                e_value=24.5 if is_pos else 2.1,
                conformal_p=0.015 if is_pos else 0.22,
                epistemic_sd=0.18,
                capture_ts=1_700_000_000.0 + idx * 0.25,
            )
            session.add(ev)
            await session.flush()
            session.add(
                PatternFeedback(
                    tenant_id=t1.id,
                    event_id=ev.id,
                    user_id=owner1.id,
                    label="true_escalated" if is_pos else "false_benign",
                    reason_code=None if is_pos else "play",
                    reviewer_role="owner",
                )
            )
        await session.commit()
        users = {
            "owner1": owner1,
            "owner2": owner2,
            "admin1": admin1,
            "viewer1": viewer1,
            "other_owner": other_owner,
        }
        ids = {
            "t1": t1.id,
            "site1": site1.id,
            "site2": site2.id,
            "cam_live": cam_live.id,
            "cam_shadow": cam_shadow.id,
        }

    # 3. Verify PatternStage transient Redis telemetry, camera_epistemic_sd, trace copy, and <48 B pt.rk packet budget
    transient_kv: dict[str, tuple[str, int | None]] = {}

    class FakeTransientRedis:
        def set(self, key: str, value: str, ex: int | None = None):
            transient_kv[key] = (value, ex)
            return True

    class FakeMainRedis:
        def xadd(self, *_a, **_k):
            return b"1-0"

        def xlen(self, *_a):
            return 1

        def get(self, *_a):
            return None

        def set(self, *_a, **_k):
            return True

        def hset(self, *_a, **_k):
            return 1

        def expire(self, *_a, **_k):
            return True

    class FakePoseSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

        def run(self, _names, feeds):
            n = feeds["input"].shape[0]
            sx = np.zeros((n, 17, 384), dtype=np.float32)
            sy = np.zeros((n, 17, 512), dtype=np.float32)
            sx[:, :, 192] = 0.94
            sy[:, 5:7, 150] = 0.94
            sy[:, 11:13, 280] = 0.94
            sy[:, 9:11, 100] = 0.94
            sy[:, 15:17, 460] = 0.94
            return [sx, sy]

    dummy_onnx = tmp_path / "pose_dummy.onnx"
    dummy_onnx.write_bytes(b"pose")
    pose_worker = PoseWorker(PoseEngine(dummy_onnx, session_factory=lambda _p: FakePoseSession(), verify=False), start=False)
    now_clk = [500.0]
    wall_clk = [1_700_005_000.0]
    stage = PatternStage(
        worker=pose_worker,
        config=SentinelConfig().patterns,
        redis_client=FakeMainRedis(),
        transient_redis_client=FakeTransientRedis(),
        spool_dir=tmp_path / "spool",
        clock=lambda: now_clk[0],
        wall_clock=lambda: wall_clk[0],
    )
    traces: list[str] = []
    trace_sink = SimpleNamespace(
        emit=lambda _stg, msg, **_kw: traces.append(msg),
        emit_throttled=lambda _k, _i, _stg, msg, **_kw: traces.append(msg),
    )
    stage.set_settings(
        ids["cam_live"],
        EffectivePatternSettings(
            camera_id=ids["cam_live"],
            enabled=True,
            shadow=True,
            patterns={k: True for k in ("rapid_approach", "weapon_near_hand")},
            weapon_classes=frozenset({"knife"}),
        ),
        trace=trace_sink,
    )
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    last_pt = None
    for step in range(18):
        now_clk[0] += 1.0 / 15.0
        wall_clk[0] += 1.0 / 15.0
        xa = 310.0 + step * 11.0
        tr1 = SimpleNamespace(track_id=1, class_name="person", bbox=(xa, 180.0, xa + 90.0, 520.0), velocity=(160.0, 0.0), created_at=490.0, gate_violation=False)
        tr2 = SimpleNamespace(track_id=2, class_name="person", bbox=(540.0, 180.0, 630.0, 520.0), velocity=(0.0, 0.0), created_at=490.0, gate_violation=False)
        pf = stage.process(
            ids["cam_live"], trace_sink, frame, [tr1, tr2],
            [("knife", (xa + 35.0, 210.0, xa + 65.0, 255.0), 0.48)],
            seq=step + 1, capture_ts=wall_clk[0],
        )
        while pose_worker.run_once():
            pass
        if pf.pt and "risk" in pf.pt:
            last_pt = pf.pt

    assert last_pt is not None and "rk" in last_pt
    assert stage.camera_epistemic_sd(ids["cam_live"]) > 0.0
    t_key = risk_camera_key(ids["cam_live"])
    assert t_key in transient_kv and transient_kv[t_key][1] == RISK_CAMERA_TTL_S
    parsed_t = json.loads(transient_kv[t_key][0])
    assert set(parsed_t) == {"epistemic_sd", "max_log_e"}
    assert any("log_e=" in line and "conf_p=" in line and "epi_sd=" in line for line in traces)
    for line in traces:
        assert "%" not in line
        for banned in catalog.BANNED_WORDS:
            assert banned not in line.lower()

    # Check <48 B rk wire budget and live_relay shadow viewer stripping
    rk_fragment = json.dumps({"rk": last_pt["rk"]}, separators=(",", ":"))
    assert len(rk_fragment.encode("utf-8")) < 48
    kps = np.ones((17, 2), dtype=np.float64) * 100.0
    conf = np.ones(17, dtype=np.float64) * 0.9
    full_pkt = build_perception_packet(
        seq=1,
        ts=wall_clk[0],
        width=1280,
        height=720,
        infer_ms=8.0,
        ai_fps=15.0,
        tracks=[TrackView(1, "person", 0.9, (10, 10, 90, 200), 2.0, (1.0, 0.0))],
        pt={**last_pt, "sk": [skeleton_entry((10, 10, 90, 200), kps, conf)]},
    )
    assert len(encode_packet(full_pkt)) <= MAX_PACKET_BYTES
    viewer_sanitized = sanitize_packet(full_pkt, role="viewer", mode="guard")
    owner_sanitized = sanitize_packet(full_pkt, role="owner", mode="analyst")
    assert viewer_sanitized is not None and "rk" not in viewer_sanitized["pt"]
    assert owner_sanitized is not None and owner_sanitized["pt"]["rk"] == last_pt["rk"]

    # 4. API & RBAC checks on /api/patterns/risk/* + dual-owner calibration approval + propensity sampling
    from sentinel.api import risk as risk_api

    async def _fake_transient_reader(camera_ids: list[int]) -> dict[int, dict[str, float]]:
        return {cid: {"epistemic_sd": 0.21, "max_log_e": 1.84} for cid in camera_ids}

    monkeypatch.setattr(risk_api, "read_transient_camera_risk", _fake_transient_reader)

    def client_for(role_key: str) -> AsyncClient:
        active_user = users[role_key]

        async def _db():
            async for s in get_session(engine):
                yield s

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_current_user] = lambda: active_user
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    try:
        # Opt in to sampling and record propensity-weighted samples
        async with client_for("owner1") as c_o1:
            r_samp = await c_o1.put(f"/api/patterns/sites/{ids['site1']}/sampling", json={"opt_in": True})
            assert r_samp.status_code == 200

        async for session in get_session(engine):
            cam_obj = await session.get(Camera, ids["cam_live"])
            assert cam_obj is not None
            stored = await sampling.record_sample(
                session,
                cam_obj,
                "rapid_approach",
                {"approach_speed": 0.15, "min_distance": 2.4, "motion_zscore": -0.1},
                sampling_propensity=0.05,
            )
            assert stored is True
            await session.commit()

        # Viewer RBAC: status 200 (shadow camera telemetry redacted!), fairness 403, export 403
        async with client_for("viewer1") as c_v:
            st_v = await c_v.get("/api/patterns/risk/status")
            assert st_v.status_code == 200
            cams_v = {c["camera_id"]: c for c in st_v.json()["cameras"]}
            assert cams_v[ids["cam_live"]]["telemetry"] == {"epistemic_sd": 0.21, "max_log_e": 1.84}
            assert cams_v[ids["cam_shadow"]]["telemetry"] is None
            assert (await c_v.get("/api/patterns/risk/fairness")).status_code == 403
            assert (await c_v.get("/api/patterns/risk/export-training-windows")).status_code == 403

        # Admin RBAC: fairness 200, export-training-windows 403 (strict tenant owner only!)
        async with client_for("admin1") as c_a:
            fair_a = await c_a.get("/api/patterns/risk/fairness?q_fdr=0.05")
            assert fair_a.status_code == 200
            assert fair_a.json()["fdr_method"] == "benjamini_hochberg_step_up"
            assert (await c_a.get("/api/patterns/risk/export-training-windows")).status_code == 403

        # Dual-owner HT calibration propose -> owner1 self-approve rejected 403 -> owner2 approves 200!
        async with client_for("owner1") as c_o1:
            prop = await c_o1.post(
                "/api/patterns/calibration/propose",
                json={"site_id": ids["site1"], "pattern": "rapid_approach", "use_samples": True},
            )
            assert prop.status_code == 201
            cal_id = prop.json()["id"]
            assert prop.json()["has_laplace_hessian"] is True
            assert (await c_o1.post(f"/api/patterns/calibration/{cal_id}/approve")).status_code == 403

            # Cross-tenant export site_id -> 404
            assert (await c_o1.get(f"/api/patterns/risk/export-training-windows?site_id={ids['site2']}")).status_code == 404

            # Valid owner training export -> 200, allowlisted features only, zero pixels/track_id/identity
            exp = await c_o1.get(f"/api/patterns/risk/export-training-windows?site_id={ids['site1']}")
            assert exp.status_code == 200
            exp_body = exp.json()
            assert exp_body["count"] >= 30
            assert exp_body["window_t"] == 8
            for win in exp_body["windows"]:
                assert set(win) == {"pattern", "label", "sampling_propensity", "role_weight", "base_logit", "frames"}
                assert 0.01 <= win["sampling_propensity"] <= 1.0
                assert len(win["frames"]) == 8
                for fdict in win["frames"]:
                    assert set(fdict) <= catalog.FEATURE_ALLOWLIST

        async with client_for("owner2") as c_o2:
            appr = await c_o2.post(f"/api/patterns/calibration/{cal_id}/approve")
            assert appr.status_code == 200 and appr.json()["self_approved"] is False

            st_o2 = await c_o2.get("/api/patterns/risk/status")
            assert st_o2.status_code == 200
            assert any(c["id"] == cal_id and c["has_laplace_hessian"] is True for c in st_o2.json()["calibrations"])

        # Verify audit log + Merkle block recorded for training export
        async for session in get_session(engine):
            audit_actions = set(
                (await session.execute(select(AuditLog.action).where(AuditLog.tenant_id == ids["t1"]))).scalars().all()
            )
            merkle_actions = set(
                (await session.execute(select(MerkleAuditBlock.action).where(MerkleAuditBlock.tenant_id == ids["t1"]))).scalars().all()
            )
            assert "patterns.risk_training_exported" in audit_actions
            assert "patterns.risk_training_exported" in merkle_actions
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
