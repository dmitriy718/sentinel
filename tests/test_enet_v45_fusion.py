"""Task 4 (Addition 4) tests: 25-feature / 10-pattern FP16 E-Net + tilt-centered ST-GCN fusion."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from sentinel.config import SentinelConfig
from sentinel.inference.live import MAX_PACKET_BYTES, TrackView, build_perception_packet, encode_packet
from sentinel.patterns import catalog
from sentinel.patterns.manifest import PRECURSOR_CLASSES
from sentinel.patterns.pose import PoseEngine, PoseWorker
from sentinel.patterns.scoring import SequentialRiskGate, score_pattern
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.patterns.stage import PatternStage, skeleton_entry
from sentinel.patterns.stgcn import PrecursorForecast
from sentinel.risk.eprocess import (
    ContinuousTimeEProcess,
    EProcessConfig,
    tilt_center_log_mgf,
)
from sentinel.risk.manifest import (
    ENET_FEATURES,
    ENET_FILENAME,
    ENET_MANIFEST_FILENAME,
    ENET_MODEL_NAME,
    ENET_OPSET_VERSION,
    ENET_PATTERNS,
    ENET_WINDOW_T,
    ENetManifest,
    ENetManifestError,
    enet_model_provisioned,
    load_enet_manifest,
    verify_enet_model,
    write_enet_manifest,
)
from sentinel.services.live_relay import sanitize_packet


def _parse_onnx_proto_graph(onnx_bytes: bytes) -> tuple[int, list[str], tuple[tuple[int | str, ...], ...], tuple[tuple[int | str, ...], ...]]:
    """Minimal pure-Python protobuf parser for opset, op_types, input dims, and output dims."""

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

    def _extract_dims(vi_buf: bytes) -> tuple[int | str, ...]:
        type_buf = next(v for fn, _wt, v in _fields(vi_buf) if fn == 2 and isinstance(v, bytes))
        tensor_buf = next(v for fn, _wt, v in _fields(type_buf) if fn == 1 and isinstance(v, bytes))
        shape_buf = next(v for fn, _wt, v in _fields(tensor_buf) if fn == 2 and isinstance(v, bytes))
        dims: list[int | str] = []
        for fn, _wt, dim_buf in _fields(shape_buf):
            if fn == 1 and isinstance(dim_buf, bytes):
                for dfn, _dwt, dv in _fields(dim_buf):
                    if dfn == 1 and isinstance(dv, int):
                        dims.append(dv)
                    elif dfn == 2 and isinstance(dv, bytes):
                        dims.append(dv.decode("utf-8"))
        return tuple(dims)

    model_fields = _fields(onnx_bytes)
    graph_bytes = next(v for fn, _wt, v in model_fields if fn == 7 and isinstance(v, bytes))
    opset_bytes = next(v for fn, _wt, v in model_fields if fn == 8 and isinstance(v, bytes))
    opset_ver = int(next(v for fn, _wt, v in _fields(opset_bytes) if fn == 2 and isinstance(v, int)))

    graph_fields = _fields(graph_bytes)
    op_types: list[str] = []
    in_dims: list[tuple[int | str, ...]] = []
    out_dims: list[tuple[int | str, ...]] = []
    for fn, _wt, buf in graph_fields:
        if fn == 1 and isinstance(buf, bytes):
            op = next(v.decode() for nfn, _nwt, v in _fields(buf) if nfn == 4 and isinstance(v, bytes))
            op_types.append(op)
        elif fn == 11 and isinstance(buf, bytes):
            in_dims.append(_extract_dims(buf))
        elif fn == 12 and isinstance(buf, bytes):
            out_dims.append(_extract_dims(buf))
    return opset_ver, op_types, tuple(in_dims), tuple(out_dims)


def test_enet_25_feature_10_pattern_fp16_onnx_graph_and_v2_manifest(tmp_path: Path):
    """25-feature / 10-pattern FP16 ONNX graph preserves pure 16-op zero-shape-op structure & v2 manifest."""
    from scripts.train_enet_conformal import TemporalENetMLP, serialize_enet_fp16_onnx

    assert ENET_MODEL_NAME == "sentinel-enet-conformal-v2"
    assert len(ENET_FEATURES) == 25
    assert len(ENET_PATTERNS) == 10

    torch.manual_seed(2026)
    model = TemporalENetMLP()
    x = torch.randn(4, ENET_WINDOW_T, 25, dtype=torch.float32)
    y = model(x)
    assert y.shape == (4, 1, 10)
    assert float(y.abs().max().item()) <= model.delta_bound + 1e-6

    onnx_bytes = serialize_enet_fp16_onnx(model)
    opset_ver, op_types, in_dims, out_dims = _parse_onnx_proto_graph(onnx_bytes)
    assert opset_ver == ENET_OPSET_VERSION == 18
    assert set(op_types) <= {"MatMul", "Add", "Relu", "Tanh", "Mul"}
    assert len(op_types) == 16
    assert in_dims == (("batch", 8, 25),)
    assert out_dims == (("batch", 1, 10),)

    onnx_path = tmp_path / ENET_FILENAME
    onnx_path.write_bytes(onnx_bytes)
    manifest = write_enet_manifest(
        onnx_path,
        null_mgf_log_z={pat: 0.22 for pat in ENET_PATTERNS},
    )
    assert manifest.name == "sentinel-enet-conformal-v2"
    assert len(manifest.features) == 25
    assert len(manifest.patterns) == 10
    verified = verify_enet_model(onnx_path)
    assert verified.name == "sentinel-enet-conformal-v2"
    assert verified.sha256 == manifest.sha256


def test_v1_manifest_fails_closed_and_risk_api_surfaces_schema_mismatch(tmp_path: Path, monkeypatch):
    """Old v1 manifests fail closed cleanly in ENetManifest.from_dict() and /api/patterns/risk/status."""
    from sentinel.api.risk import _enet_status_block

    risk_dir = tmp_path / "models" / "risk"
    risk_dir.mkdir(parents=True, exist_ok=True)
    onnx_path = risk_dir / ENET_FILENAME
    onnx_path.write_bytes(b"fake-v1-onnx-payload")

    v1_features = sorted(
        {
            "approach_speed",
            "min_distance",
            "wrist_peak_speed",
            "wrist_peak_accel",
            "limb_energy_asymmetry",
            "reaction_impulse",
            "alternation_count",
            "overlap_low_velocity_s",
            "hip_descent_speed",
            "post_fall_stillness_s",
            "aspect_change",
            "raised_arm",
            "object_wrist_distance",
            "group_size",
            "track_divergence",
            "dwell_s",
            "motion_zscore",
            "facing_valid",
        }
    )
    v1_patterns = sorted(
        {
            "rapid_approach",
            "contact_impulse",
            "multi_person_rapid_movement",
            "person_down",
            "weapon_near_hand",
            "crowd_convergence",
            "extended_dwell",
        }
    )
    v1_raw = {
        "name": "sentinel-enet-conformal-v1",
        "filename": ENET_FILENAME,
        "sha256": "a" * 64,
        "size_bytes": onnx_path.stat().st_size,
        "opset_version": 18,
        "dtype": "float16",
        "window_t": 8,
        "features": v1_features,
        "patterns": v1_patterns,
        "delta_bound": 1.5,
        "null_mgf_log_z": {p: 0.1 for p in v1_patterns},
        "scorer_version": "priors-2026-12-15",
        "created_at": "2026-12-15T00:00:00+00:00",
    }
    manifest_path = risk_dir / ENET_MANIFEST_FILENAME
    manifest_path.write_text(json.dumps(v1_raw), encoding="utf-8")

    with pytest.raises(ENetManifestError, match="sentinel-enet-conformal-v2"):
        ENetManifest.from_dict(v1_raw)

    with pytest.raises(ENetManifestError, match="sentinel-enet-conformal-v2"):
        load_enet_manifest(manifest_path)

    # Even if someone renames v1 to v2 without upgrading features/patterns, it must still fail closed.
    v1_renamed = {**v1_raw, "name": "sentinel-enet-conformal-v2"}
    with pytest.raises(ENetManifestError, match="feature"):
        ENetManifest.from_dict(v1_renamed)

    # Missing name field must also fail closed.
    no_name = {k: v for k, v in v1_raw.items() if k != "name"}
    with pytest.raises(ENetManifestError, match="sentinel-enet-conformal-v2"):
        ENetManifest.from_dict(no_name)

    monkeypatch.setenv("SENTINEL_STORAGE__MODELS_DIR", str(tmp_path / "models"))
    cfg = SentinelConfig()
    assert enet_model_provisioned(cfg) is False

    status = _enet_status_block()
    assert status["provisioned"] is False
    assert status["expected_name"] == "sentinel-enet-conformal-v2"
    assert status["feature_dim"] == 25
    assert status["pattern_dim"] == 10
    assert status["reason"] == "schema_mismatch"
    assert isinstance(status["error"], str) and "sentinel-enet-conformal-v2" in status["error"]
    assert str(tmp_path) not in status["error"]


def test_bootstrap_dataset_and_new_feature_range_bounds():
    """Bootstrap dataset covers all 25 features / 10 patterns, clamps all 7 new features, and calibrates < 1.5 on cal_idx."""
    from scripts.train_enet_conformal import (
        TemporalENetMLP,
        _clamp_synthetic_feature,
        _stratified_train_cal_split,
        build_synthetic_bootstrap_dataset,
        calibrate_null_mgf_log_z,
    )

    assert _clamp_synthetic_feature("pocket_tuck_ratio", -0.4) == 0.0
    assert _clamp_synthetic_feature("pocket_tuck_ratio", 1.7) == 1.0
    assert _clamp_synthetic_feature("crouch_shield_ratio", -0.2) == 0.0
    assert _clamp_synthetic_feature("crouch_shield_ratio", 1.4) == 1.0
    assert _clamp_synthetic_feature("tandem_speed_corr", -2.5) == -1.0
    assert _clamp_synthetic_feature("tandem_speed_corr", 2.5) == 1.0
    assert _clamp_synthetic_feature("tandem_speed_corr", -0.45) == pytest.approx(-0.45)
    assert _clamp_synthetic_feature("wrist_torso_dwell_s", -1.0) == 0.0
    assert _clamp_synthetic_feature("egress_accel", -0.8) == 0.0
    assert _clamp_synthetic_feature("follow_distance", -0.5) == 0.0
    assert _clamp_synthetic_feature("pacing_reversals", -2.0) == 0.0

    ds = build_synthetic_bootstrap_dataset(samples_per_pattern=80, seed=17)
    assert ds.sequences.ndim == 3 and ds.sequences.shape[1:] == (ENET_WINDOW_T, 25)
    assert ds.sequences.dtype == np.float16
    assert np.all(np.isfinite(ds.sequences))

    gids = ds.resolved_group_ids()
    tr_idx, cal_idx = _stratified_train_cal_split(ds.pattern_idx, ds.labels, group_id=gids, seed=17)
    assert set(gids[tr_idx].tolist()).isdisjoint(set(gids[cal_idx].tolist()))

    for pat_idx, pat_name in enumerate(ENET_PATTERNS):
        pat_mask = ds.pattern_idx == pat_idx
        assert int(np.sum(pat_mask & (ds.labels >= 0.5))) >= 1
        cal_neg = int(np.sum((ds.pattern_idx[cal_idx] == pat_idx) & (ds.labels[cal_idx] < 0.5)))
        assert cal_neg >= 24, f"Pattern {pat_name} has only {cal_neg} held-out negatives in cal_idx"

    torch.manual_seed(17)
    model = TemporalENetMLP().eval()
    with torch.no_grad():
        cal_out = model(torch.as_tensor(ds.sequences[cal_idx], dtype=torch.float32))[:, 0, :].numpy()
    mgf_map = calibrate_null_mgf_log_z(cal_out, ds.pattern_idx[cal_idx], ds.labels[cal_idx], delta_bound=1.5)
    for pat_name in ENET_PATTERNS:
        assert 0.0 <= mgf_map[pat_name] < 1.5, f"Bootstrap cal_idx pattern {pat_name} hit ceiling {mgf_map[pat_name]}"


def test_composable_cli_corpus_and_input_json_provenance_and_negative_coverage(tmp_path: Path):
    """--corpus and --input-json compose cleanly, enforce provenance, split leak-free by group_id, and calibrate < 1.5 on cal_idx."""
    from scripts.datasets_patterns import BehavioralCorpusConfig, export_behavioral_corpus
    from scripts.train_enet_conformal import (
        TemporalENetMLP,
        TrainingDataset,
        _parse_args,
        _stratified_train_cal_split,
        calibrate_null_mgf_log_z,
        ensure_multiclass_negative_coverage,
        load_corpus_dataset,
        load_training_dataset,
    )

    corpus_dir = tmp_path / "corpus"
    export_behavioral_corpus(
        corpus_dir,
        BehavioralCorpusConfig(samples_per_class=12, fps=12.0, seed=42, include_hard_negatives=True),
    )

    hn_json = tmp_path / "hard_negatives.json"
    hn_json.write_text(
        json.dumps(
            {
                "v": 1,
                "windows": [
                    {
                        "pattern": "rapid_approach",
                        "label": 0,
                        "sampling_propensity": 0.1,
                        "role_weight": 1.0,
                        "frames": [{"approach_speed": 0.1, "min_distance": 2.5, "motion_zscore": -0.2}] * 8,
                    }
                    for _ in range(6)
                ],
            }
        ),
        encoding="utf-8",
    )

    # CLI must allow --corpus and --input-json together, and reject missing sources.
    args = _parse_args(["--corpus", str(corpus_dir), "--input-json", str(hn_json), "--out", str(tmp_path / "out")])
    assert args.corpus == corpus_dir
    assert args.input_json == hn_json
    with pytest.raises(SystemExit):
        _parse_args(["--out", str(tmp_path / "out")])

    # Provenance enforcement: fail closed on research_byod or missing provenance (top-level or per-record).
    bad_dir = tmp_path / "bad_byod"
    bad_dir.mkdir()
    meta_raw = json.loads((corpus_dir / "metadata.json").read_text(encoding="utf-8"))
    (bad_dir / "metadata.json").write_text(
        json.dumps({**meta_raw, "provenance": "research_byod"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="clean_commercial"):
        load_corpus_dataset(bad_dir)

    missing_dir = tmp_path / "missing_prov"
    missing_dir.mkdir()
    (missing_dir / "metadata.json").write_text(
        json.dumps({k: v for k, v in meta_raw.items() if k != "provenance"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="clean_commercial"):
        load_corpus_dataset(missing_dir)

    poisoned_windows = [dict(w) for w in meta_raw["windows"]]
    poisoned_windows[0]["provenance"] = "research_byod"
    poisoned_dir = tmp_path / "poisoned_rec"
    poisoned_dir.mkdir()
    (poisoned_dir / "metadata.json").write_text(
        json.dumps({**meta_raw, "windows": poisoned_windows}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="clean_commercial"):
        load_corpus_dataset(poisoned_dir)

    # Verify both load_corpus_dataset() alone and composed (--corpus + --input-json) have zero group_id leakage
    # across train/cal splits and calibrate null_mgf_log_z < 1.5 strictly on the held-out cal_idx split.
    torch.manual_seed(42)
    model = TemporalENetMLP().eval()

    corpus_ds = load_corpus_dataset(corpus_dir)
    composed = load_training_dataset(corpus_path=corpus_dir, input_json=hn_json, seed=42)
    for label_name, ds in (("corpus", corpus_ds), ("composed", composed)):
        assert ds.sequences.ndim == 3 and ds.sequences.shape[1:] == (8, 25)
        assert np.all(np.isfinite(ds.sequences))
        gids = ds.resolved_group_ids()
        tr_idx, cal_idx = _stratified_train_cal_split(ds.pattern_idx, ds.labels, group_id=gids, seed=42)
        assert tr_idx.size > 0 and cal_idx.size > 0
        assert set(gids[tr_idx].tolist()).isdisjoint(set(gids[cal_idx].tolist())), (
            f"{label_name} leaked physical windows across train/cal split"
        )

        with torch.no_grad():
            cal_out = model(torch.as_tensor(ds.sequences[cal_idx], dtype=torch.float32))[:, 0, :].numpy()
        p_cal = ds.pattern_idx[cal_idx]
        y_cal = ds.labels[cal_idx]
        mgf_map = calibrate_null_mgf_log_z(cal_out, p_cal, y_cal, delta_bound=1.5)
        assert set(mgf_map) == set(ENET_PATTERNS)
        for pat_idx, pat_name in enumerate(ENET_PATTERNS):
            cal_neg_mask = (p_cal == pat_idx) & (y_cal < 0.5)
            assert int(np.sum(cal_neg_mask)) >= 20, (
                f"{label_name} pattern {pat_name} has only {int(np.sum(cal_neg_mask))} held-out negatives"
            )
            assert 0.0 <= mgf_map[pat_name] < 1.5, (
                f"{label_name} pattern {pat_name} hit delta_bound ceiling ({mgf_map[pat_name]}) on cal_idx"
            )
            tilted = tilt_center_log_mgf(
                cal_out[cal_neg_mask, pat_idx],
                manifest_log_z=mgf_map[pat_name],
                delta_bound=1.5,
            )
            assert float(np.mean(tilted)) <= 1.0 + 1e-6

    # Verify ensure_multiclass_negative_coverage draws distinct windows from sibling_pool (not duplicating tiny neg_pool)
    # and preserves donor group_ids so group-level splitting stays strictly leak-free.
    rng = np.random.default_rng(9)
    n_donor = 30
    tiny_ds = TrainingDataset(
        sequences=rng.normal(0.0, 0.5, size=(n_donor, 8, 25)).astype(np.float16),
        pattern_idx=np.array([0] * 2 + [i % len(ENET_PATTERNS) for i in range(n_donor - 2)], dtype=np.int64),
        labels=np.array([0.0, 0.0] + [1.0] * (n_donor - 2), dtype=np.float32),
        base_logits=np.zeros(n_donor, dtype=np.float32),
        ht_weights=np.ones(n_donor, dtype=np.float32),
        group_id=np.arange(n_donor, dtype=np.int64),
    )
    balanced = ensure_multiclass_negative_coverage(tiny_ds, min_negatives_per_pattern=20, seed=9)
    b_gids = balanced.resolved_group_ids()
    # Pattern 1 should have pulled distinct donor windows from BOTH the 2 negatives AND sibling_pool (20 distinct gids).
    p1_neg_gids = b_gids[(balanced.pattern_idx == 1) & (balanced.labels < 0.5)]
    assert p1_neg_gids.size == 20
    assert len(set(p1_neg_gids.tolist())) == 20
    tr_b, cal_b = _stratified_train_cal_split(balanced.pattern_idx, balanced.labels, group_id=b_gids, seed=9)
    assert set(b_gids[tr_b].tolist()).isdisjoint(set(b_gids[cal_b].tolist()))


def test_tilt_centered_stgcn_fusion_preserves_villes_inequality():
    """ST-GCN residual fusion into SequentialRiskGate is strictly tilt-centered and preserves Ville's inequality."""
    from sentinel.risk.eprocess import stgcn_pattern_tilted_evalue

    rng = np.random.default_rng(20261219)
    p0 = 0.18
    alpha = 0.05
    cfg = EProcessConfig(alpha_target=alpha, p0_default=p0)

    # 1. Cold-start (no null residuals, no manifest_log_z) must NEVER inflate e-value > 1.0 under H0.
    fc_hot = PrecursorForecast(
        camera_id=1,
        scores={"approach_surge": 0.95},
        epistemic_sd=0.05,
        time_to_contact_s=0.8,
        confirmed_precursor="approach_surge",
        emit_alert=True,
    )
    cold_e, _raw = stgcn_pattern_tilted_evalue("rapid_approach", fc_hot, null_residuals=None)
    assert cold_e is not None and 0.0 < cold_e <= 1.0

    # 2. Calibrated Monte Carlo under H0 across 1,500 variable-FPS trajectories with correlated ST-GCN noise.
    null_cal = rng.normal(-0.8, 0.55, size=256)
    n_traj = 1500
    n_steps = 80
    beta_a = 1.6
    beta_b = beta_a * (1.0 - p0) / p0
    ever_fired = 0
    for i in range(n_traj):
        ep = ContinuousTimeEProcess(cfg)
        ts = 100.0
        fired = False
        p_hats = rng.beta(beta_a, beta_b, size=n_steps)
        dts = rng.uniform(0.05, 0.35, size=n_steps)
        sg_deltas = rng.normal(-0.8, 0.55, size=n_steps)
        sg_tilted = tilt_center_log_mgf(sg_deltas, manifest_log_z=0.0, null_residuals=null_cal, delta_bound=1.5)
        for s in range(n_steps):
            ts += float(dts[s])
            step = ep.observe(
                f"t{i}",
                float(p_hats[s]),
                capture_ts=ts,
                max_gap_s=0.50,
                alpha_t=alpha,
                p0=p0,
                stgcn_tilted_e=float(sg_tilted[s]),
            )
            if step.fired:
                fired = True
                break
        if fired:
            ever_fired += 1

    empirical_fpr = ever_fired / n_traj
    assert empirical_fpr <= alpha + 0.015, f"Ville's inequality violated with ST-GCN fusion: FPR={empirical_fpr:.4f}"

    # 3. SequentialRiskGate.observe() deduplicates repeated identical PrecursorForecast instances
    #    so one camera-level forecast never inflates _stgcn_null_residuals across frames/groups.
    gate = SequentialRiskGate(cooldown_s=30.0)
    calm_res = score_pattern("rapid_approach", {"approach_speed": 0.1, "min_distance": 2.4, "motion_zscore": -0.2})
    fc_calm = PrecursorForecast(
        camera_id=1,
        scores={"approach_surge": 0.08},
        epistemic_sd=0.06,
        time_to_contact_s=5.2,
        confirmed_precursor=None,
        emit_alert=False,
    )
    for step_idx in range(30):
        dec = gate.observe(
            calm_res,
            group=frozenset({1, 2 + (step_idx % 3)}),
            capture_ts=10.0 + step_idx * 0.1,
            stage="early_warning",
            shadow=False,
            max_gap_s=0.5,
            stgcn_forecast=fc_calm,
        )
        assert dec.fire is False
    assert len(gate._stgcn_null_residuals["rapid_approach"]) == 1

    # Distinct PrecursorForecast instances DO append one residual each.
    for extra_idx in range(3):
        fc_next = PrecursorForecast(
            camera_id=1,
            scores={"approach_surge": 0.09 + 0.01 * extra_idx},
            epistemic_sd=0.06,
            time_to_contact_s=5.0,
            confirmed_precursor=None,
            emit_alert=False,
        )
        gate.observe(
            calm_res,
            group=frozenset({1, 2}),
            capture_ts=20.0 + extra_idx * 0.1,
            stage="early_warning",
            shadow=False,
            max_gap_s=0.5,
            stgcn_forecast=fc_next,
        )
    assert len(gate._stgcn_null_residuals["rapid_approach"]) == 4

    # Bool score values must be rejected cleanly (fail closed).
    fc_bool = PrecursorForecast(
        camera_id=1,
        scores={"approach_surge": True},  # type: ignore[dict-item]
        epistemic_sd=0.05,
        time_to_contact_s=1.0,
        confirmed_precursor=None,
        emit_alert=False,
    )
    assert stgcn_pattern_tilted_evalue("rapid_approach", fc_bool) == (None, None)


def test_stage_stgcn_pt_sg_rk_budget_trace_and_live_relay_stripping(tmp_path: Path):
    """PatternStage keeps pt['rk'] < 48 B, exposes compact pt['sg'], logs calm trace, and live_relay strips sg for viewers."""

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

    class FakeSTGCNForecaster:
        def forecast(self, camera_id, skeletons, *, pair_features=None, ts=0.0):
            return PrecursorForecast(
                camera_id=int(camera_id),
                scores={
                    "rapid_arm_raise": 0.21,
                    "postural_collapse": 0.05,
                    "concealment_tuck": 0.04,
                    "grab_and_egress": 0.03,
                    "evasive_loiter": 0.06,
                    "approach_surge": 0.84,
                    "crowd_compression": 0.09,
                    "tandem_tailgate": 0.07,
                },
                epistemic_sd=0.08,
                time_to_contact_s=1.15,
                confirmed_precursor="approach_surge",
                emit_alert=True,
                contributing_regions=("upper_limb", "torso"),
                device="cuda:0",
            )

    dummy_onnx = tmp_path / "pose_dummy.onnx"
    dummy_onnx.write_bytes(b"pose")
    pose_worker = PoseWorker(PoseEngine(dummy_onnx, session_factory=lambda _p: FakePoseSession(), verify=False), start=False)
    now_clk = [500.0]
    wall_clk = [1_700_005_000.0]
    stage = PatternStage(
        worker=pose_worker,
        config=SentinelConfig().patterns,
        redis_client=FakeMainRedis(),
        spool_dir=tmp_path / "spool",
        stgcn_forecaster=FakeSTGCNForecaster(),
        clock=lambda: now_clk[0],
        wall_clock=lambda: wall_clk[0],
    )
    traces: list[str] = []
    trace_sink = SimpleNamespace(
        emit=lambda _stg, msg, **_kw: traces.append(msg),
        emit_throttled=lambda _k, _i, _stg, msg, **_kw: traces.append(msg),
    )
    stage.set_settings(
        7,
        EffectivePatternSettings(
            camera_id=7,
            enabled=True,
            shadow=False,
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
        tr1 = SimpleNamespace(
            track_id=1,
            class_name="person",
            bbox=(xa, 180.0, xa + 90.0, 520.0),
            velocity=(160.0, 0.0),
            created_at=490.0,
            gate_violation=False,
        )
        tr2 = SimpleNamespace(
            track_id=2,
            class_name="person",
            bbox=(540.0, 180.0, 630.0, 520.0),
            velocity=(0.0, 0.0),
            created_at=490.0,
            gate_violation=False,
        )
        pf = stage.process(
            7,
            trace_sink,
            frame,
            [tr1, tr2],
            [("knife", (xa + 35.0, 210.0, xa + 65.0, 255.0), 0.48)],
            seq=step + 1,
            capture_ts=wall_clk[0],
        )
        while pose_worker.run_once():
            pass
        if pf.pt and "risk" in pf.pt and "sg" in pf.pt:
            last_pt = pf.pt

    assert last_pt is not None
    assert "rk" in last_pt and "sg" in last_pt
    assert last_pt["sg"] == {"top_precursor": "approach_surge", "ttc_s": 1.15, "conf": 0.84}

    # Strict < 48 B wire budget for pt["rk"] preserved!
    rk_fragment = json.dumps({"rk": last_pt["rk"]}, separators=(",", ":"))
    assert len(rk_fragment.encode("utf-8")) < 48

    # Trace includes calm ST-GCN corroboration with zero '%' and zero BANNED_WORDS.
    assert any("stgcn=approach_surge" in line and "ttc=" in line for line in traces)
    for line in traces:
        assert "%" not in line
        for banned in catalog.BANNED_WORDS:
            assert banned not in line.lower()

    # Full perception packet stays within MAX_PACKET_BYTES.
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

    # live_relay.sanitize_packet() strips sg for viewer (all modes) and non-analyst modes, preserves for owner/admin analyst.
    for role, mode in (
        ("viewer", "guard"),
        ("viewer", "analyst"),
        ("viewer", "cinematic"),
        ("owner", "guard"),
        ("admin", "guard"),
        ("owner", "cinematic"),
    ):
        san = sanitize_packet(full_pkt, role=role, mode=mode)
        assert san is not None and "sg" not in san["pt"], f"sg leaked to role={role} mode={mode}"

    for role in ("owner", "admin"):
        san = sanitize_packet(full_pkt, role=role, mode="analyst")
        assert san is not None and san["pt"]["sg"] == last_pt["sg"]

    # Whitelist hardening: injected invalid precursor or extra keys inside sg are rejected/stripped.
    bad_pkt = {
        **full_pkt,
        "pt": {
            **full_pkt["pt"],
            "sg": {"top_precursor": "unknown_evil_class", "ttc_s": 1.0, "conf": 0.9, "track_id": 99},
        },
    }
    san_bad = sanitize_packet(bad_pkt, role="owner", mode="analyst")
    assert san_bad is not None and "sg" not in san_bad["pt"]

    extra_pkt = {
        **full_pkt,
        "pt": {
            **full_pkt["pt"],
            "sg": {"top_precursor": PRECURSOR_CLASSES[0], "ttc_s": 1.2, "conf": 0.77, "name": "Alice", "track_id": 5},
        },
    }
    san_extra = sanitize_packet(extra_pkt, role="owner", mode="analyst")
    assert san_extra is not None
    assert san_extra["pt"]["sg"] == {"top_precursor": PRECURSOR_CLASSES[0], "ttc_s": 1.2, "conf": 0.77}

    # PatternStage._stgcn_summary rejects bool score/ttc fields cleanly.
    bool_fc = PrecursorForecast(
        camera_id=7,
        scores={"approach_surge": True},  # type: ignore[dict-item]
        epistemic_sd=0.05,
        time_to_contact_s=True,  # type: ignore[arg-type]
        confirmed_precursor="approach_surge",
        emit_alert=False,
    )
    assert PatternStage._stgcn_summary(bool_fc) is None

    # A fresh empty forecast (sg=None) clears stale pt['sg'] from the current frame's packet.
    class EmptySTGCNForecaster:
        def forecast(self, camera_id, skeletons, *, pair_features=None, ts=0.0):
            return PrecursorForecast(
                camera_id=int(camera_id),
                scores={k: 0.0 for k in PRECURSOR_CLASSES},
                epistemic_sd=0.05,
                time_to_contact_s=6.0,
                confirmed_precursor=None,
                emit_alert=False,
            )

    stage.stgcn_forecaster = EmptySTGCNForecaster()
    cleared_pt = None
    for extra_step in range(3):
        now_clk[0] += 1.0 / 15.0
        wall_clk[0] += 1.0 / 15.0
        xa = 500.0
        tr1 = SimpleNamespace(
            track_id=1,
            class_name="person",
            bbox=(xa, 180.0, xa + 90.0, 520.0),
            velocity=(160.0, 0.0),
            created_at=490.0,
            gate_violation=False,
        )
        tr2 = SimpleNamespace(
            track_id=2,
            class_name="person",
            bbox=(540.0, 180.0, 630.0, 520.0),
            velocity=(0.0, 0.0),
            created_at=490.0,
            gate_violation=False,
        )
        pf_clear = stage.process(
            7,
            trace_sink,
            frame,
            [tr1, tr2],
            [("knife", (xa + 35.0, 210.0, xa + 65.0, 255.0), 0.48)],
            seq=20 + extra_step,
            capture_ts=wall_clk[0],
        )
        while pose_worker.run_once():
            pass
        if pf_clear.pt is not None:
            cleared_pt = pf_clear.pt
    assert cleared_pt is not None and "sg" not in cleared_pt
