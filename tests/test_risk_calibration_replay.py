"""Rank 30 — Calibration Replay Benchmarks, RiskDriftMonitor, ENet Ed25519 Signing & Tenant Drift API."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from httpx import ASGITransport, AsyncClient

from sentinel.api import risk as risk_api
from sentinel.api.deps import get_current_user, get_db_session
from sentinel.main import app
from sentinel.metrics.exporter import global_metrics_registry
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.pattern import PatternCameraSettings
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.patterns import catalog
from sentinel.patterns.scoring import SequentialRiskGate, score_pattern
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.patterns.stage import STATUS_KEY, PatternStage
from sentinel.risk import (
    DRIFT_NOMINAL,
    DRIFT_RECALIBRATION_RECOMMENDED,
    DRIFT_WARNING,
    ENET_FILENAME,
    ENET_MANIFEST_FILENAME,
    ENET_PATTERNS,
    ContinuousTimeEProcess,
    CudaUncertaintyProjector,
    DriftSnapshot,
    ENetManifest,
    ENetManifestError,
    EProcessConfig,
    RegimeAdaptiveConformal,
    RiskDriftMonitor,
    classify_scene_regime,
    enet_manifest_signing_payload,
    sha256_file,
    sign_enet_manifest,
    simulate_eprocess_batch,
    verify_enet_artifact,
    verify_enet_manifest_signature,
    write_enet_manifest,
)
from sentinel.utils.security import hash_password

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "risk_calibration_replay.json"


@pytest.fixture(autouse=True)
def _reset_prom_registry():
    global_metrics_registry.reset()
    yield
    global_metrics_registry.reset()


def _load_replay_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _generate_ed25519_pem_pair() -> tuple[bytes, bytes]:
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.PKCS8,
        encryption_algorithm=NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def test_calibration_replay_fixture_schema_and_sha256_integrity():
    """Versioned calibration replay fixture has valid schema, SHA-256 digest, and allowlisted features."""
    doc = _load_replay_fixture()
    assert doc["schema_version"] == "1.0.0"
    assert doc["dataset_id"] == "sentinel-risk-calibration-replay-v1"
    scenarios = doc["scenarios"]
    assert {
        "null_hypothesis_control",
        "missing_observations_gap_resets",
        "abrupt_regime_and_score_shift",
        "ood_covariate_shift",
    } <= set(scenarios)

    canonical = json.dumps(scenarios, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    expected_sha = hashlib.sha256(canonical).hexdigest()
    assert doc["scenarios_sha256"] == expected_sha

    for step in scenarios["ood_covariate_shift"]["stream"]:
        assert set(step["features"]) <= catalog.FEATURE_ALLOWLIST


def test_empirical_null_false_alarm_control_500_trajectories():
    """500 independent null trajectories through ContinuousTimeEProcess satisfy P_H0(ever_fired) <= alpha + margin."""
    doc = _load_replay_fixture()
    sc = doc["scenarios"]["null_hypothesis_control"]
    alpha = float(sc["alpha"])
    margin = float(sc["alpha_margin"])
    p0 = float(sc["p0"])
    n_traj = int(sc["num_trajectories"])
    n_steps = int(sc["steps_per_trajectory"])
    max_gap_s = float(sc["max_gap_s"])
    assert n_traj == 500

    # 1. Verify exact step-by-step replay on verbatim fixture trajectories + cross-check batch simulator.
    sample_trajs = sc["sample_trajectories"]
    sample_p = np.array([[s["p_hat"] for s in t["steps"]] for t in sample_trajs], dtype=np.float64)
    sample_dt = np.array([[s["dt_s"] for s in t["steps"]] for t in sample_trajs], dtype=np.float64)
    batch_fired, batch_max_l = simulate_eprocess_batch(
        sample_p, sample_dt, p0=p0, alpha=alpha, max_gap_s=max_gap_s
    )
    for idx, traj in enumerate(sample_trajs):
        ep = ContinuousTimeEProcess(EProcessConfig(alpha_target=alpha, p0_default=p0))
        ts = 1000.0
        fired_any = False
        max_l = 0.0
        for step_idx, item in enumerate(traj["steps"]):
            if step_idx == 0:
                ts = 1000.0
            else:
                ts += float(item["dt_s"])
            res = ep.observe(
                traj["trajectory_id"],
                float(item["p_hat"]),
                capture_ts=ts,
                max_gap_s=max_gap_s,
                alpha_t=alpha,
                p0=p0,
            )
            fired_any = fired_any or res.fired
            max_l = max(max_l, res.log_e)
        assert fired_any == bool(batch_fired[idx])
        assert max_l >= 0.0

    # 2. Run 500 independent null trajectories directly through ContinuousTimeEProcess.
    rng = np.random.default_rng(int(sc["seed"]))
    dt_choices = np.asarray(sc["dt_choices_s"], dtype=np.float64)
    beta_a = float(sc["beta_a"])
    beta_b = float(sc["beta_b"])
    assert abs((beta_a / (beta_a + beta_b)) - p0) < 1e-9

    fired_count = 0
    monitor = RiskDriftMonitor()
    for traj_idx in range(n_traj):
        ep = ContinuousTimeEProcess(EProcessConfig(alpha_target=alpha, p0_default=p0))
        dts = rng.choice(dt_choices, size=n_steps)
        ps = rng.beta(beta_a, beta_b, size=n_steps)
        ts = 5000.0
        traj_fired = False
        for t in range(n_steps):
            if t > 0:
                ts += float(dts[t])
            step = ep.observe(
                f"null_{traj_idx}",
                float(ps[t]),
                capture_ts=ts,
                max_gap_s=max_gap_s,
                alpha_t=alpha,
                p0=p0,
            )
            if step.fired:
                traj_fired = True
        if traj_fired:
            fired_count += 1

    # Also verify stationary null eta_eff does not cause false drift alarms.
    null_etas = rng.normal(loc=-2.0, scale=0.18, size=120)
    last_snap = None
    for eta in null_etas:
        last_snap = monitor.observe(
            1,
            "rapid_approach",
            eta_eff=float(eta),
            is_ood=False,
            alpha_t=alpha,
            alpha_target=alpha,
        )
    assert last_snap is not None
    assert last_snap.state == "nominal"
    assert last_snap.state_code == DRIFT_NOMINAL

    empirical_fpr = fired_count / n_traj
    assert empirical_fpr <= alpha + margin, (
        f"Empirical null FPR {empirical_fpr:.4f} exceeded alpha + margin ({alpha + margin:.4f})"
    )


def test_missing_observations_and_bursty_frame_drops_reset_wealth_without_fpr_inflation():
    """Gaps > max_gap_s reset reflected e-process wealth to W=1.0 (log_e=0.0) without inflating FPR or drift."""
    doc = _load_replay_fixture()
    sc = doc["scenarios"]["missing_observations_gap_resets"]
    alpha = float(sc["alpha"])
    margin = float(sc["alpha_margin"])
    p0 = float(sc["p0"])
    max_gap_s = float(sc["max_gap_s"])

    # 1. Explicit gap sequences verify exact wealth reset behavior.
    for seq in sc["explicit_gap_sequences"]:
        ep = ContinuousTimeEProcess(EProcessConfig(alpha_target=alpha, p0_default=p0))
        key = seq["sequence_id"]
        seq_gap = float(seq["max_gap_s"])
        prev_log_e = 0.0
        for item in seq["steps"]:
            step = ep.observe(
                key,
                float(item["p_hat"]),
                capture_ts=float(item["capture_ts"]),
                max_gap_s=seq_gap,
                alpha_t=alpha,
                p0=p0,
            )
            if item["expect_gap_reset"]:
                # Prior step built positive wealth; gap > max_gap_s reset pre-step wealth to W=1 (log_e=0),
                # and low post-gap p_hat keeps log_e == 0.0 and W == 1.0!
                assert prev_log_e > 0.0
                assert step.log_e == pytest.approx(0.0, abs=1e-12)
                assert step.e_value == pytest.approx(1.0, abs=1e-12)
                assert step.fired is False
            prev_log_e = step.log_e

    # 2. Batch bursty frame drops (gap_dt_s = 1.25s > max_gap_s = 0.50s) across 250 null trajectories.
    bench = sc["batch_gap_benchmark"]
    rng = np.random.default_rng(int(bench["seed"]))
    n_traj = int(bench["num_trajectories"])
    n_steps = int(bench["steps_per_trajectory"])
    gap_prob = float(bench["gap_prob"])
    gap_dt = float(bench["gap_dt_s"])
    norm_dt = float(bench["normal_dt_s"])
    assert gap_dt > max_gap_s

    fired_count = 0
    drift_mon = RiskDriftMonitor()
    for i in range(n_traj):
        ep = ContinuousTimeEProcess(EProcessConfig(alpha_target=alpha, p0_default=p0))
        ps = rng.beta(float(bench["beta_a"]), float(bench["beta_b"]), size=n_steps)
        gaps = rng.random(size=n_steps) < gap_prob
        ts = 2000.0
        ever = False
        for t in range(n_steps):
            if t > 0:
                ts += gap_dt if gaps[t] else norm_dt
            step = ep.observe(
                f"gap_{i}",
                float(ps[t]),
                capture_ts=ts,
                max_gap_s=max_gap_s,
                alpha_t=alpha,
                p0=p0,
            )
            if step.fired:
                ever = True
            if i == 0:
                # Feed logit of p_hat into drift monitor to ensure bursty drops don't falsely drift.
                p_clamped = min(1.0 - 1e-4, max(1e-4, float(ps[t])))
                eta_est = float(np.log(p_clamped / (1.0 - p_clamped)))
                drift_mon.observe(
                    10,
                    "rapid_approach",
                    eta_eff=eta_est,
                    is_ood=False,
                    alpha_t=alpha,
                    alpha_target=alpha,
                )
        if ever:
            fired_count += 1

    fpr = fired_count / n_traj
    assert fpr <= alpha + margin, f"Gap-injected FPR {fpr:.4f} exceeded {alpha + margin:.4f}"
    snap = drift_mon.snapshot(10, "rapid_approach")
    assert snap.state == "nominal"
    assert snap.state_code == DRIFT_NOMINAL


def test_abrupt_regime_and_score_shift_adapts_aci_and_triggers_drift_and_prometheus():
    """Abrupt day->night_low_fps & low->dense_crowd shift adapts alpha_t, transitions drift 0->1->2, updates Prometheus."""
    doc = _load_replay_fixture()
    sc = doc["scenarios"]["abrupt_regime_and_score_shift"]
    cam_id = int(sc["camera_id"])
    pattern = str(sc["pattern"])
    alpha_target = float(sc["alpha_target"])
    gamma = float(sc["gamma"])
    min_fps = float(sc["min_fps"])

    # 1. Verify regime transitions classification.
    for case in sc["regime_transitions"]:
        got = classify_scene_regime(
            person_count=int(case["person_count"]),
            effective_fps=float(case["effective_fps"]),
            min_fps=float(case["min_fps"]),
            is_night=bool(case["is_night"]),
        )
        assert got == case["expected_regime"], f"Failed regime case {case['label']}"

    # 2. Replay abrupt regime + score shift through RegimeAdaptiveConformal + RiskDriftMonitor + Prometheus.
    aci = RegimeAdaptiveConformal(
        alpha_target=alpha_target,
        gamma=gamma,
        warm_start_scores=sc["warm_start_null_scores"],
    )
    monitor = RiskDriftMonitor(
        window_size=64,
        alpha_floor_ratio=0.25,
        ph_delta=0.05,
        ph_warn_lambda=4.0,
        ph_recal_lambda=8.0,
    )

    states_seen: list[str] = []
    min_alpha_seen = alpha_target
    baseline_states: set[str] = set()
    regimes_visited: set[str] = set()

    for item in sc["stream"]:
        regime = classify_scene_regime(
            person_count=int(item["person_count"]),
            effective_fps=float(item["effective_fps"]),
            min_fps=min_fps,
            is_night=bool(item["is_night"]),
        )
        regimes_visited.add(regime)
        dec = aci.observe(
            float(item["eta_eff"]),
            regime=regime,
            sigma_epi=0.25,
            is_null_sample=bool(item["is_null_sample"]),
        )
        min_alpha_seen = min(min_alpha_seen, dec.alpha_t)
        snap = monitor.observe(
            cam_id,
            pattern,
            eta_eff=dec.eta_eff,
            is_ood=dec.abstained_ood,
            alpha_t=dec.alpha_t,
            alpha_target=aci.alpha_target,
        )
        global_metrics_registry.set_risk_drift_state(cam_id, pattern, snap.state_code)
        states_seen.append(snap.state)
        if item["phase"] == "baseline_nominal":
            baseline_states.add(snap.state)

    assert {"low_crowd:day", "dense_crowd:night_low_fps"} <= regimes_visited
    assert baseline_states == {"nominal"}
    assert min_alpha_seen <= 0.25 * alpha_target

    # Verify clean progression nominal -> warning -> recalibration_recommended!
    assert "nominal" in states_seen
    assert "warning" in states_seen
    assert "recalibration_recommended" in states_seen
    assert states_seen.index("nominal") < states_seen.index("warning") < states_seen.index("recalibration_recommended")

    final_snap = monitor.snapshot(cam_id, pattern)
    assert isinstance(final_snap, DriftSnapshot)
    assert final_snap.state == "recalibration_recommended"
    assert final_snap.state_code == DRIFT_RECALIBRATION_RECOMMENDED
    assert final_snap.ph_statistic >= monitor.ph_recal_lambda
    assert final_snap.mean_shift > 0.0
    assert final_snap.alpha_floor_pressure is True
    assert len(final_snap.reasons) >= 1

    # Verify Prometheus gauge sentinel_risk_drift_state updated to 2.0!
    prom_text = global_metrics_registry.generate_prometheus_text()
    assert f'sentinel_risk_drift_state{{camera_id="{cam_id}",pattern="{pattern}"}} 2.0' in prom_text

    # 3. Verify ACI alpha_t recovers upward when null stream returns below quantile.
    alpha_before_recovery = aci.alpha_for("dense_crowd:night_low_fps")
    for s in sc["aci_recovery_scores"]:
        aci.observe(float(s), regime="dense_crowd:night_low_fps", sigma_epi=0.2, is_null_sample=True)
    alpha_after_recovery = aci.alpha_for("dense_crowd:night_low_fps")
    assert alpha_after_recovery > alpha_before_recovery

    # 4. Verify two-sided Page-Hinkley catches downward shifts and reset clears camera state.
    down_mon = RiskDriftMonitor(window_size=64, ph_delta=0.05, ph_warn_lambda=4.0, ph_recal_lambda=8.0)
    for _ in range(30):
        down_mon.observe(99, "rapid_approach", eta_eff=0.5, is_ood=False)
    for _ in range(30):
        down_snap = down_mon.observe(99, "rapid_approach", eta_eff=-1.0, is_ood=False)
    assert down_snap.state == "recalibration_recommended"
    assert down_snap.mean_shift < 0.0
    down_mon.reset(99)
    assert down_mon.snapshot(99, "rapid_approach").observations == 0
    assert down_mon.summary()["cameras"] == {}


def test_ood_covariate_shift_triggers_projector_abstention_and_drift_alert():
    """Covariate shift (sigma_epi > tau_ood) triggers CudaUncertaintyProjector abstention & RiskDriftMonitor OOD drift."""
    doc = _load_replay_fixture()
    sc = doc["scenarios"]["ood_covariate_shift"]
    cam_id = int(sc["camera_id"])
    pattern = str(sc["pattern"])
    tau_ood = float(sc["tau_ood"])
    hessian_inv = {"diag": list(sc["hessian_inv_diag"])}

    projector = CudaUncertaintyProjector(require_cuda=False, tau_ood=tau_ood)
    gate = SequentialRiskGate(tau_ood=tau_ood, require_cuda=False)
    gate.configure_pattern_risk(pattern, hessian_inv=hessian_inv)
    monitor = RiskDriftMonitor(window_size=40, ood_warn_rate=0.15, ood_recal_rate=0.35)

    states_seen: list[str] = []
    ts = 3000.0
    for item in sc["stream"]:
        ts += 0.10
        feats = dict(item["features"])
        unc = projector.evaluate(pattern, feats, hessian_inv=hessian_inv)
        assert unc.ood_abstain is bool(item["expect_ood"])
        if item["expect_ood"]:
            assert unc.sigma_epi > tau_ood
        else:
            assert unc.sigma_epi <= tau_ood

        scored = score_pattern(pattern, feats)
        decision = gate.observe(
            scored,
            group=frozenset({1, 2}),
            capture_ts=ts,
            stage="early_warning",
            shadow=False,
            max_gap_s=0.50,
            regime="low_crowd:day",
        )
        if item["expect_ood"]:
            assert decision.fire is False
            assert decision.reason == "ood_abstain"

        snap = monitor.observe(
            cam_id,
            pattern,
            eta_eff=decision.eta_eff,
            is_ood=(decision.reason == "ood_abstain"),
            alpha_t=decision.alpha_t,
            alpha_target=decision.alpha_target,
        )
        global_metrics_registry.set_risk_drift_state(cam_id, pattern, snap.state_code)
        states_seen.append(snap.state)

    assert "nominal" in states_seen
    assert "warning" in states_seen
    assert "recalibration_recommended" in states_seen

    final_snap = monitor.snapshot(cam_id, pattern)
    assert final_snap.state == "recalibration_recommended"
    assert final_snap.state_code == DRIFT_RECALIBRATION_RECOMMENDED
    assert final_snap.ood_rate >= 0.35
    assert any("ood_rate" in r for r in final_snap.reasons)

    prom_text = global_metrics_registry.generate_prometheus_text()
    assert f'sentinel_risk_drift_state{{camera_id="{cam_id}",pattern="{pattern}"}} 2.0' in prom_text


def test_pattern_stage_wires_drift_monitor_prometheus_and_status_publish(tmp_path: Path):
    """PatternStage updates RiskDriftMonitor, Prometheus gauge, status()['drift_summary'], and Redis STATUS_KEY."""

    class _FakeWorker:
        running = True
        gpu_bus = None

        class _Counters:
            pose_ms: list[float] = []
            posed_at: list[float] = []
            crops_posed = 0
            dropped = {"queue": 0, "error": 0, "stale": 0}

        class _Breaker:
            last_error = None

            def snapshot(self):
                return {"state": "closed", "backoff_s": 30.0, "retry_in_s": None, "opened": 0}

        counters = _Counters()
        breaker = _Breaker()
        engine = SimpleNamespace(provider="CUDAExecutionProvider")

        def poll(self, _camera_id):
            return []

        def submit(self, _job):
            return None

        def stop(self):
            return None

    class _FakeRedis:
        def __init__(self):
            self.kv: dict[str, str] = {}
            self.hashes: dict[str, dict[str, str]] = {}

        def set(self, key, val, ex=None):
            self.kv[key] = val

        def hset(self, key, mapping=None):
            self.hashes[key] = dict(mapping or {})

        def expire(self, key, ttl):
            return True

        def xlen(self, _stream):
            return 0

    class _Trace:
        def emit(self, *_a, **_k):
            return None

        def emit_throttled(self, *_a, **_k):
            return None

    drift_mon = RiskDriftMonitor(window_size=32, ood_warn_rate=0.15, ood_recal_rate=0.35, min_observations=4)
    stage = PatternStage(
        worker=_FakeWorker(),
        drift_monitor=drift_mon,
        spool_dir=tmp_path / "spool",
        enabled=True,
    )
    settings = EffectivePatternSettings(
        camera_id=7,
        enabled=True,
        shadow=False,
        sensitivity="standard",
        patterns={p: (p == "extended_dwell") for p in catalog.PATTERNS},
        zones=[
            SimpleNamespace(
                zone_id=1,
                kind="dwell",
                polygon=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
                dwell_s=5.0,
                patterns=[],
            )
        ],
    )
    stage.set_settings(7, settings)
    # Force high Laplace variance so extended_dwell observations trigger OOD abstention and drift escalation.
    stage.set_risk_calibration(7, "extended_dwell", hessian_inv={"diag": [4.0, 4.0]})

    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    track = SimpleNamespace(
        track_id=11,
        class_name="person",
        bbox=(80.0, 60.0, 160.0, 200.0),
        velocity=(0.0, 0.0),
        created_at=1000.0,
        gate_violation=False,
    )
    trace = _Trace()
    for step_i in range(10):
        stage.process(7, trace, frame, [track], seq=step_i, capture_ts=1000.0 + step_i * 0.25)

    snap = stage.drift_monitor.snapshot(7, "extended_dwell")
    assert snap.observations == 10
    assert snap.state == "recalibration_recommended"
    assert snap.state_code == DRIFT_RECALIBRATION_RECOMMENDED

    status = stage.status()
    assert "drift_summary" in status
    assert status["drift_summary"]["overall_state"] == "recalibration_recommended"
    assert status["drift_summary"]["cameras"]["7"]["patterns"]["extended_dwell"]["state_code"] == 2

    prom_text = global_metrics_registry.generate_prometheus_text()
    assert 'sentinel_risk_drift_state{camera_id="7",pattern="extended_dwell"} 2.0' in prom_text

    fake_redis = _FakeRedis()
    stage.publish_status(fake_redis)
    published = json.loads(fake_redis.kv[STATUS_KEY])
    assert published["drift_summary"]["overall_state"] == "recalibration_recommended"
    assert "7" in published["drift_summary"]["cameras"]

    stage.forget(7)
    assert stage.drift_monitor.summary()["cameras"] == {}


def test_enet_manifest_ed25519_signing_calibration_provenance_and_tamper_rejection(tmp_path: Path):
    """ENetManifest supports calibration provenance + Ed25519 signing and fails closed on tampering."""
    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    _other_priv, other_pub_pem = _generate_ed25519_pem_pair()

    onnx_path = tmp_path / ENET_FILENAME
    onnx_path.write_bytes(b"deterministic-enet-fp16-onnx-bytes-rank30")
    cal_sha = sha256_file(FIXTURE_PATH)
    cal_summary = {
        "null_fpr": 0.012,
        "brier": 0.038,
        "ece": 0.016,
        "calibration_samples": 500,
    }

    manifest = write_enet_manifest(
        onnx_path,
        null_mgf_log_z={pat: 0.15 for pat in ENET_PATTERNS},
        calibration_dataset_sha256=cal_sha,
        calibration_summary=cal_summary,
        signing_private_key_pem=priv_pem,
    )
    assert manifest.calibration_dataset_sha256 == cal_sha
    assert manifest.calibration_summary == cal_summary
    assert manifest.signature_b64 is not None
    assert manifest.signer_fingerprint is not None and len(manifest.signer_fingerprint) == 64

    # Signing payload canonically excludes signature fields.
    preimage = json.loads(enet_manifest_signing_payload(manifest).decode("utf-8"))
    assert "signature_b64" not in preimage
    assert "signer_fingerprint" not in preimage
    assert preimage["calibration_dataset_sha256"] == cal_sha
    assert preimage["calibration_summary"] == cal_summary

    # Direct signature verification and sign_enet_manifest helper.
    assert verify_enet_manifest_signature(manifest, pub_pem) is True
    resigned = sign_enet_manifest(manifest.to_dict(), priv_pem)
    assert verify_enet_manifest_signature(resigned, pub_pem) is True

    # Full artifact + signature verification passes with matching key.
    verified = verify_enet_artifact(
        onnx_path,
        signing_public_key_pem=pub_pem,
        require_signature=True,
    )
    assert verified.sha256 == manifest.sha256
    assert verified.calibration_dataset_sha256 == cal_sha

    # 1. Wrong public key fails closed.
    with pytest.raises(ENetManifestError, match="fingerprint|signature"):
        verify_enet_artifact(onnx_path, signing_public_key_pem=other_pub_pem, require_signature=True)

    # 2. require_signature=True without public key fails closed.
    with pytest.raises(ENetManifestError, match="signing_public_key_pem"):
        verify_enet_artifact(onnx_path, require_signature=True)

    # 3. Tampered manifest JSON on disk fails closed.
    manifest_path = tmp_path / ENET_MANIFEST_FILENAME
    orig_manifest_text = manifest_path.read_text(encoding="utf-8")
    tampered = json.loads(orig_manifest_text)
    tampered["calibration_summary"]["null_fpr"] = 0.0001
    manifest_path.write_text(json.dumps(tampered, indent=2, sort_keys=True), encoding="utf-8")
    with pytest.raises(ENetManifestError, match="signature verification failed"):
        verify_enet_artifact(onnx_path, signing_public_key_pem=pub_pem, require_signature=True)
    manifest_path.write_text(orig_manifest_text, encoding="utf-8")

    # 4. Tampered ONNX artifact fails closed.
    orig_bytes = onnx_path.read_bytes()
    onnx_path.write_bytes(orig_bytes[:-1] + bytes([orig_bytes[-1] ^ 0xFF]))
    with pytest.raises(ENetManifestError, match="SHA-256 mismatch"):
        verify_enet_artifact(onnx_path, signing_public_key_pem=pub_pem, require_signature=True)
    onnx_path.write_bytes(orig_bytes)

    # 5. Unsigned legacy v2 manifest works when require_signature=False, fails when require_signature=True.
    unsigned_dir = tmp_path / "unsigned"
    unsigned_dir.mkdir()
    u_onnx = unsigned_dir / ENET_FILENAME
    u_onnx.write_bytes(b"unsigned-v2-enet-bytes")
    u_manifest = write_enet_manifest(u_onnx, null_mgf_log_z={pat: 0.1 for pat in ENET_PATTERNS})
    assert u_manifest.signature_b64 is None
    assert u_manifest.calibration_dataset_sha256 == ""
    assert u_manifest.calibration_summary == {}
    # Simulate legacy JSON lacking the new optional fields altogether.
    u_mpath = unsigned_dir / ENET_MANIFEST_FILENAME
    legacy_raw = json.loads(u_mpath.read_text(encoding="utf-8"))
    legacy_raw.pop("calibration_dataset_sha256", None)
    legacy_raw.pop("calibration_summary", None)
    u_mpath.write_text(json.dumps(legacy_raw), encoding="utf-8")
    loaded_legacy = ENetManifest.from_dict(legacy_raw)
    assert loaded_legacy.calibration_dataset_sha256 == ""
    assert loaded_legacy.calibration_summary == {}
    assert verify_enet_artifact(u_onnx).sha256 == u_manifest.sha256
    with pytest.raises(ENetManifestError, match="missing Ed25519 signature"):
        verify_enet_artifact(u_onnx, signing_public_key_pem=pub_pem, require_signature=True)


@pytest.mark.asyncio
async def test_risk_status_api_exposes_tenant_filtered_drift_block(tmp_path: Path, monkeypatch):
    """GET /api/patterns/risk/status filters drift strictly by tenant cameras and redacts shadow cameras for viewers."""
    db_path = tmp_path / "risk_drift_api.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    users: dict[str, User] = {}
    cam_ids: dict[str, int] = {}
    async for session in get_session(engine):
        t1 = Tenant(name="TenantAlpha", slug="tenant-alpha")
        t2 = Tenant(name="TenantBeta", slug="tenant-beta")
        session.add_all([t1, t2])
        await session.flush()

        owner_a = User(
            tenant_id=t1.id,
            email="owner@alpha.test",
            password_hash=hash_password("pass1234"),
            role="owner",
            is_active=True,
        )
        viewer_a = User(
            tenant_id=t1.id,
            email="viewer@alpha.test",
            password_hash=hash_password("pass1234"),
            role="viewer",
            is_active=True,
        )
        owner_b = User(
            tenant_id=t2.id,
            email="owner@beta.test",
            password_hash=hash_password("pass1234"),
            role="owner",
            is_active=True,
        )
        cam_a_live = Camera(tenant_id=t1.id, name="AlphaLive", source_type="rtsp", source_uri="rtsp://a/live")
        cam_a_shadow = Camera(tenant_id=t1.id, name="AlphaShadow", source_type="rtsp", source_uri="rtsp://a/shadow")
        cam_b_live = Camera(tenant_id=t2.id, name="BetaLive", source_type="rtsp", source_uri="rtsp://b/live")
        session.add_all([owner_a, viewer_a, owner_b, cam_a_live, cam_a_shadow, cam_b_live])
        await session.flush()

        session.add_all(
            [
                PatternCameraSettings(tenant_id=t1.id, camera_id=cam_a_live.id, enabled=True, shadow=False),
                PatternCameraSettings(tenant_id=t1.id, camera_id=cam_a_shadow.id, enabled=True, shadow=True),
                PatternCameraSettings(tenant_id=t2.id, camera_id=cam_b_live.id, enabled=True, shadow=False),
            ]
        )
        await session.commit()
        users = {"owner_a": owner_a, "viewer_a": viewer_a, "owner_b": owner_b}
        cam_ids = {"a_live": cam_a_live.id, "a_shadow": cam_a_shadow.id, "b_live": cam_b_live.id}
        break

    # Build a multi-tenant drift summary: Tenant B is recalibration_recommended (2),
    # Tenant A shadow is warning (1), Tenant A live is nominal (0).
    raw_drift_summary = {
        "overall_state": "recalibration_recommended",
        "overall_state_code": DRIFT_RECALIBRATION_RECOMMENDED,
        "cameras": {
            str(cam_ids["a_live"]): {
                "state": "nominal",
                "state_code": DRIFT_NOMINAL,
                "patterns": {
                    "rapid_approach": DriftSnapshot(
                        camera_id=cam_ids["a_live"],
                        pattern="rapid_approach",
                        state="nominal",
                        state_code=DRIFT_NOMINAL,
                        ood_rate=0.0,
                        alpha_floor_pressure=False,
                        alpha_t=0.05,
                        alpha_target=0.05,
                        ph_statistic=0.4,
                        mean_shift=0.01,
                        observations=40,
                        reasons=(),
                    ).to_dict()
                },
            },
            str(cam_ids["a_shadow"]): {
                "state": "warning",
                "state_code": DRIFT_WARNING,
                "patterns": {
                    "rapid_approach": DriftSnapshot(
                        camera_id=cam_ids["a_shadow"],
                        pattern="rapid_approach",
                        state="warning",
                        state_code=DRIFT_WARNING,
                        ood_rate=0.20,
                        alpha_floor_pressure=False,
                        alpha_t=0.04,
                        alpha_target=0.05,
                        ph_statistic=4.6,
                        mean_shift=0.55,
                        observations=40,
                        reasons=("ood_rate_warning:0.20>=0.15",),
                    ).to_dict()
                },
            },
            str(cam_ids["b_live"]): {
                "state": "recalibration_recommended",
                "state_code": DRIFT_RECALIBRATION_RECOMMENDED,
                "patterns": {
                    "rapid_approach": DriftSnapshot(
                        camera_id=cam_ids["b_live"],
                        pattern="rapid_approach",
                        state="recalibration_recommended",
                        state_code=DRIFT_RECALIBRATION_RECOMMENDED,
                        ood_rate=0.50,
                        alpha_floor_pressure=True,
                        alpha_t=0.005,
                        alpha_target=0.05,
                        ph_statistic=11.2,
                        mean_shift=1.40,
                        observations=50,
                        reasons=("ood_rate_recalibration:0.50>=0.35",),
                    ).to_dict()
                },
            },
        },
    }

    async def _fake_transient(_cids):
        return {}

    async def _fake_drift():
        return raw_drift_summary

    monkeypatch.setattr(risk_api, "read_transient_camera_risk", _fake_transient)
    monkeypatch.setattr(risk_api, "read_risk_drift_summary", _fake_drift)

    async def override_db():
        async for s in get_session(engine):
            yield s

    active_user = {"u": users["owner_a"]}
    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_current_user] = lambda: active_user["u"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Owner A sees both Alpha cameras, NEVER Beta's camera, and overall_state is "warning" (NOT Beta's "recalibration_recommended")
            active_user["u"] = users["owner_a"]
            res_oa = await client.get("/api/patterns/risk/status")
            assert res_oa.status_code == 200
            drift_oa = res_oa.json()["drift"]
            assert drift_oa["overall_state"] == "warning"
            assert drift_oa["overall_state_code"] == DRIFT_WARNING
            assert set(drift_oa["cameras"]) == {str(cam_ids["a_live"]), str(cam_ids["a_shadow"])}
            assert str(cam_ids["b_live"]) not in drift_oa["cameras"]

            # Viewer A has shadow camera redacted from drift too -> sees only a_live ("nominal")
            active_user["u"] = users["viewer_a"]
            res_va = await client.get("/api/patterns/risk/status")
            assert res_va.status_code == 200
            drift_va = res_va.json()["drift"]
            assert drift_va["overall_state"] == "nominal"
            assert drift_va["overall_state_code"] == DRIFT_NOMINAL
            assert set(drift_va["cameras"]) == {str(cam_ids["a_live"])}

            # Owner B sees ONLY Beta's camera ("recalibration_recommended"), NEVER Alpha's cameras
            active_user["u"] = users["owner_b"]
            res_ob = await client.get("/api/patterns/risk/status")
            assert res_ob.status_code == 200
            drift_ob = res_ob.json()["drift"]
            assert drift_ob["overall_state"] == "recalibration_recommended"
            assert drift_ob["overall_state_code"] == DRIFT_RECALIBRATION_RECOMMENDED
            assert set(drift_ob["cameras"]) == {str(cam_ids["b_live"])}
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_ast_zero_face_imports_in_risk_drift_module():
    """AST proof: sentinel/risk/drift.py never imports sentinel.faces.* or biometric identity modules."""
    drift_path = REPO_ROOT / "sentinel" / "risk" / "drift.py"
    source = drift_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(drift_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces"), f"Forbidden import {alias.name}"
                assert alias.name != "sentinel.services.live_identity"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces"), f"Forbidden import from {node.module}"
            assert node.module != "sentinel.services.live_identity"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "faces:resolved" not in node.value


def test_pattern_stage_from_config_passes_enet_signing_key_and_require_signature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """PatternStage.from_config forwards enet_signing_public_key_path and enet_require_signature into ENetSession."""
    from sentinel.config import SentinelConfig

    _priv_pem, pub_pem = _generate_ed25519_pem_pair()
    pub_path = tmp_path / "enet_pub.pem"
    pub_path.write_bytes(pub_pem)

    captured_calls: list[dict[str, Any]] = []

    class _FakeENetSession:
        def __init__(self, model_path, **kwargs) -> None:
            captured_calls.append({"model_path": Path(model_path), **kwargs})

        def close(self) -> None:
            pass

    class _FakePoseEngine:
        provider = "CUDAExecutionProvider"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    cfg = SentinelConfig()
    cfg.patterns.enabled = True
    cfg.patterns.enet_signing_public_key_path = str(pub_path)
    cfg.patterns.enet_require_signature = False  # setting key path implies require_signature=True
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.storage.logs_dir = str(tmp_path / "logs")

    monkeypatch.setattr("sentinel.risk.manifest.enet_model_provisioned", lambda _c: True)
    monkeypatch.setattr("sentinel.risk.eprocess.ENetSession", _FakeENetSession)
    monkeypatch.setattr("sentinel.patterns.manifest.stgcn_model_provisioned", lambda _c: None)
    monkeypatch.setattr("sentinel.patterns.manifest.resolve_pose_model", lambda _d: tmp_path / "pose.onnx")
    monkeypatch.setattr("sentinel.patterns.pose.PoseEngine", _FakePoseEngine)

    stage = PatternStage.from_config(cfg, start_worker=False)
    try:
        assert stage._enet_session is not None
        assert len(captured_calls) == 1
        call = captured_calls[0]
        assert call["signing_public_key_pem"] == pub_pem
        assert call["require_signature"] is True
    finally:
        stage.stop()

    # Unreadable E-Net signing key path fails closed (never instantiates ENetSession without key).
    captured_calls.clear()
    cfg_bad = SentinelConfig()
    cfg_bad.patterns.enabled = True
    cfg_bad.patterns.enet_signing_public_key_path = str(tmp_path / "missing_enet.pem")
    cfg_bad.patterns.enet_require_signature = True
    cfg_bad.storage.models_dir = str(tmp_path / "models")
    cfg_bad.storage.logs_dir = str(tmp_path / "logs")

    stage_bad = PatternStage.from_config(cfg_bad, start_worker=False)
    try:
        assert stage_bad._enet_session is None
        assert captured_calls == []
    finally:
        stage_bad.stop()
