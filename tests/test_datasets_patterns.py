"""Task 1 tests (Addition 1): Behavioral precursor corpus & causal skeleton normalization."""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pytest

from scripts.datasets_patterns import (
    HARD_NEGATIVE_FOILS,
    PAIR_SCENE_PRECURSOR_CLASSES,
    PATTERN_DATASET_PROVENANCE,
    SINGLE_PERSON_STGCN_CLASSES,
    BehavioralCorpusConfig,
    export_behavioral_corpus,
    generate_clean_behavioral_corpus,
    import_poselift_byod,
)
from sentinel.patterns.catalog import BANNED_WORDS, FEATURE_ALLOWLIST
from sentinel.patterns.stgcn import (
    STGCN_TEMPORAL_WINDOW,
    causal_normalize_skeleton_sequence,
)
from sentinel.risk.conformal import validate_allowlisted_features


def _make_standing_sequence(t_len: int = STGCN_TEMPORAL_WINDOW, *, shift=(300.0, 200.0), scale: float = 80.0) -> np.ndarray:
    """Synthetic valid upright COCO-17 sequence in pixel coordinates with slight motion."""
    template = np.array(
        [
            [0.00, -1.35],
            [-0.07, -1.42],
            [0.07, -1.42],
            [-0.14, -1.36],
            [0.14, -1.36],
            [-0.36, -1.00],
            [0.36, -1.00],
            [-0.46, -0.52],
            [0.46, -0.52],
            [-0.44, -0.05],
            [0.44, -0.05],
            [-0.22, 0.00],
            [0.22, 0.00],
            [-0.24, 0.85],
            [0.24, 0.85],
            [-0.26, 1.65],
            [0.26, 1.65],
        ],
        dtype=np.float32,
    )
    seq = np.zeros((t_len, 17, 3), dtype=np.float32)
    for t in range(t_len):
        drift = np.array([t * 2.5, t * 0.4], dtype=np.float32)
        seq[t, :, :2] = template * scale + np.asarray(shift, dtype=np.float32) + drift
        seq[t, 9, 1] -= t * 1.5  # gentle left wrist lift
        seq[t, :, 2] = 0.92
    return seq


def test_causal_normalize_strict_no_future_leakage_and_bitwise_identical():
    rng = np.random.default_rng(7)
    seq_a = _make_standing_sequence(24)
    seq_b = seq_a.copy()

    # Mutate ONLY future frames t >= 12 with extreme values, NaNs, and infs
    cutoff = 11
    seq_b[cutoff + 1 :, :, :2] = rng.normal(0.0, 1e6, size=(24 - cutoff - 1, 17, 2)).astype(np.float32)
    seq_b[cutoff + 1, 9, 0] = np.nan
    seq_b[cutoff + 2, 10, 1] = np.inf
    seq_b[cutoff + 1 :, :, 2] = 1.0

    norm_a = causal_normalize_skeleton_sequence(seq_a)
    norm_b = causal_normalize_skeleton_sequence(seq_b)

    assert norm_a.shape == (24, 17, 3)
    assert norm_a.dtype == np.float32
    assert np.all(np.isfinite(norm_a))
    # Prefix 0..cutoff MUST be bitwise identical
    assert np.array_equal(norm_a[: cutoff + 1], norm_b[: cutoff + 1])

    # Also verify batched (N, T, 17, 3)
    batch_a = np.stack([seq_a, seq_a * 1.5], axis=0)
    batch_b = np.stack([seq_b, seq_a * 1.5], axis=0)
    nb_a = causal_normalize_skeleton_sequence(batch_a)
    nb_b = causal_normalize_skeleton_sequence(batch_b)
    assert nb_a.shape == (2, 24, 17, 3)
    assert np.array_equal(nb_a[0, : cutoff + 1], nb_b[0, : cutoff + 1])


def test_causal_normalize_forward_fills_low_conf_instead_of_zero_teleport():
    seq = _make_standing_sequence(12, shift=(500.0, 320.0), scale=90.0)
    # Drop left wrist (9) confidence below 0.3 on frames 5..7 and corrupt raw coords to (0, 0)
    seq[5:8, 9, :2] = 0.0
    seq[5:8, 9, 2] = 0.08
    # Drop right ankle (16) to NaN with low confidence
    seq[6:9, 16, :2] = np.nan
    seq[6:9, 16, 2] = 0.0

    norm = causal_normalize_skeleton_sequence(seq)
    assert np.all(np.isfinite(norm))

    # Wrist (9) must hold frame 4's normalized position rather than teleporting to (-hip/torso)
    for t in range(5, 8):
        assert np.allclose(norm[t, 9, :2], norm[4, 9, :2], atol=1e-6)
        assert norm[t, 9, 2] < 0.3
    # Ankle (16) must hold frame 5's normalized position
    for t in range(6, 9):
        assert np.allclose(norm[t, 16, :2], norm[5, 16, :2], atol=1e-6)


def test_causal_normalize_handles_desk_truncation_and_translation_scale_invariance():
    seq = _make_standing_sequence(10, shift=(250.0, 180.0), scale=70.0)
    # Lower body + hips missing from frame 0 (desk truncation)
    seq[:, 11:17, :2] = 0.0
    seq[:, 11:17, 2] = 0.05
    norm_trunc = causal_normalize_skeleton_sequence(seq)
    assert np.all(np.isfinite(norm_trunc))
    # Shoulder midpoint should sit at origin (0, 0)
    sho_mid = (norm_trunc[:, 5, :2] + norm_trunc[:, 6, :2]) * 0.5
    assert np.allclose(sho_mid, 0.0, atol=1e-5)

    # Full valid skeleton invariance under pixel shift + scale
    base = _make_standing_sequence(8, shift=(100.0, 150.0), scale=60.0)
    transformed = _make_standing_sequence(8, shift=(640.0, 310.0), scale=135.0)
    # Make drift match transformed scale so relative poses match identically
    for t in range(8):
        transformed[t, :, :2] = (base[t, :, :2] - np.array([100.0, 150.0])) * (135.0 / 60.0) + np.array([640.0, 310.0])
    assert np.allclose(
        causal_normalize_skeleton_sequence(base),
        causal_normalize_skeleton_sequence(transformed),
        atol=1e-4,
    )


def test_corpus_interfaces_provenance_hard_negatives_and_allowlist():
    assert "clean_commercial" in PATTERN_DATASET_PROVENANCE
    assert "research_byod" in PATTERN_DATASET_PROVENANCE
    assert SINGLE_PERSON_STGCN_CLASSES == (
        "rapid_arm_raise",
        "postural_collapse",
        "concealment_tuck",
        "grab_and_egress",
        "evasive_loiter",
    )
    assert PAIR_SCENE_PRECURSOR_CLASSES == (
        "approach_surge",
        "crowd_compression",
        "tandem_tailgate",
    )

    cfg = BehavioralCorpusConfig(
        samples_per_class=4,
        fps=12.0,
        window_t=24,
        seed=123,
        include_hard_negatives=True,
    )
    arrays, records = generate_clean_behavioral_corpus(cfg)
    arrays_repeat, records_repeat = generate_clean_behavioral_corpus(cfg)

    expected_n = (len(SINGLE_PERSON_STGCN_CLASSES) + len(PAIR_SCENE_PRECURSOR_CLASSES) + len(HARD_NEGATIVE_FOILS)) * 4
    assert arrays["primary_skeletons"].shape == (expected_n, 24, 17, 3)
    assert arrays["secondary_skeletons"].shape == (expected_n, 24, 17, 3)
    assert arrays["pair_features"].shape == (expected_n, 24, 8)
    assert arrays["solo_labels"].shape == (expected_n, len(SINGLE_PERSON_STGCN_CLASSES))
    assert arrays["pair_labels"].shape == (expected_n, len(PAIR_SCENE_PRECURSOR_CLASSES))
    assert arrays["is_hard_negative"].shape == (expected_n,)
    assert arrays["enet_windows"].shape == (expected_n, 8, len(FEATURE_ALLOWLIST))
    assert arrays["enet_labels"].shape == (expected_n,)

    # Deterministic across identical seeds
    assert np.array_equal(arrays["primary_skeletons"], arrays_repeat["primary_skeletons"])
    assert np.array_equal(arrays["enet_windows"], arrays_repeat["enet_windows"])
    assert len(records) == len(records_repeat) == expected_n

    # Finite outputs across all arrays
    for key, arr in arrays.items():
        if arr.dtype.kind in {"f", "i", "u"}:
            assert np.all(np.isfinite(arr)), f"non-finite values in {key}"

    seen_classes = {r["class_name"] for r in records}
    assert set(SINGLE_PERSON_STGCN_CLASSES).issubset(seen_classes)
    assert set(PAIR_SCENE_PRECURSOR_CLASSES).issubset(seen_classes)
    assert set(HARD_NEGATIVE_FOILS).issubset(seen_classes)

    fps_vals = [r["fps"] for r in records]
    assert min(fps_vals) >= 4.0 and max(fps_vals) <= 15.0
    assert max(fps_vals) - min(fps_vals) >= 4.0, "expected variable FPS across corpus"

    desk_recs = [r for r in records if r["class_name"] == "seated_desk_fidget"]
    assert desk_recs and all(r["truncated_lower_body"] for r in desk_recs)

    for rec in records:
        assert rec["provenance"] == "clean_commercial"
        assert "track_id" not in rec
        dumped_meta = json.dumps({k: v for k, v in rec.items() if k != "frames"}).lower()
        for banned in BANNED_WORDS:
            assert banned not in dumped_meta, f"banned word {banned!r} in record metadata"
        assert len(rec["frames"]) == 8
        for fdict in rec["frames"]:
            clean = validate_allowlisted_features(fdict)
            assert set(clean.keys()).issubset(FEATURE_ALLOWLIST)

    # Disabling hard negatives omits all benign foils
    cfg_no_hn = BehavioralCorpusConfig(
        samples_per_class=2,
        fps=10.0,
        window_t=24,
        seed=9,
        include_hard_negatives=False,
    )
    arr_no_hn, rec_no_hn = generate_clean_behavioral_corpus(cfg_no_hn)
    assert arr_no_hn["primary_skeletons"].shape[0] == (len(SINGLE_PERSON_STGCN_CLASSES) + len(PAIR_SCENE_PRECURSOR_CLASSES)) * 2
    assert not any(r["is_hard_negative"] for r in rec_no_hn)

    # Non-clean provenance rejected by clean generator
    with pytest.raises(ValueError, match="clean_commercial"):
        generate_clean_behavioral_corpus(
            BehavioralCorpusConfig(samples_per_class=1, fps=10.0, window_t=24, seed=1, include_hard_negatives=False, provenance="research_byod")
        )


def test_import_poselift_byod_and_export_smoke(tmp_path: Path):
    # Smoke export deterministic clean corpus
    cfg = BehavioralCorpusConfig(samples_per_class=2, fps=12.0, window_t=24, seed=5, include_hard_negatives=True)
    export_dir = tmp_path / "exported_corpus"
    out = export_behavioral_corpus(export_dir, cfg)
    assert (export_dir / "corpus.npz").is_file()
    assert (export_dir / "metadata.json").is_file()
    loaded = np.load(export_dir / "corpus.npz")
    assert loaded["primary_skeletons"].shape[0] == out["num_samples"]
    meta = json.loads((export_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["provenance"] == "clean_commercial"

    # Synthetic BYOD PoseLift clip
    pkl_dir = tmp_path / "poselift_pkls"
    ann_dir = tmp_path / "poselift_anns"
    pkl_dir.mkdir()
    ann_dir.mkdir()
    raw_seq = _make_standing_sequence(30, shift=(420.0, 260.0), scale=75.0)
    clip_data = {1: {t: raw_seq[t] for t in range(30)}}
    with (pkl_dir / "clip_001.pkl").open("wb") as f:
        pickle.dump(clip_data, f)
    ann = np.zeros(30, dtype=np.int64)
    ann[10:25] = 1
    np.save(ann_dir / "clip_001.npy", ann)

    byod_arrays, byod_records = import_poselift_byod(pkl_dir, ann_dir, map_binary_to="concealment_tuck")
    assert byod_arrays["primary_skeletons"].ndim == 4
    assert byod_arrays["primary_skeletons"].shape[1:] == (24, 17, 3)
    assert np.all(np.isfinite(byod_arrays["primary_skeletons"]))
    assert byod_arrays["enet_windows"].shape[1:] == (8, len(FEATURE_ALLOWLIST))
    assert len(byod_records) == byod_arrays["primary_skeletons"].shape[0] >= 1
    tuck_idx = SINGLE_PERSON_STGCN_CLASSES.index("concealment_tuck")
    assert any(byod_arrays["solo_labels"][i, tuck_idx] == 1.0 for i in range(len(byod_records)))
    for rec in byod_records:
        assert rec["provenance"] == "research_byod"
        for fdict in rec["frames"]:
            validate_allowlisted_features(fdict)

    with pytest.raises(ValueError, match="map_binary_to"):
        import_poselift_byod(pkl_dir, ann_dir, map_binary_to="nonexistent_class")
