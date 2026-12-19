"""Sentinel 4.0 Task 7 tests (F4.05): Causal ST-GCN precursor forecasting, privacy isolation & CUDA."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest
import torch

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_RISK_FORENSIC_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
)
from sentinel.patterns.stgcn import (
    COCO_EDGES,
    PAIR_SCENE_PRECURSOR_CLASSES,
    PRECURSOR_CLASSES,
    SINGLE_PERSON_STGCN_CLASSES,
    STGCN_TEMPORAL_WINDOW,
    CausalSTGCNForecaster,
    CausalSTGCNNet,
    build_coco_adjacency,
)


def _assert_no_face_imports(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces"), f"{path.name} imports {node.module}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces"), f"{path.name} imports {alias.name}"


def test_coco_adjacency_symmetry_and_privacy_isolation():
    adj = build_coco_adjacency()
    assert adj.shape == (17, 17)
    assert np.allclose(adj, adj.T, atol=1e-6)
    assert len(COCO_EDGES) >= 16
    assert len(SINGLE_PERSON_STGCN_CLASSES) == 5
    assert len(PAIR_SCENE_PRECURSOR_CLASSES) == 3
    assert PRECURSOR_CLASSES == (*SINGLE_PERSON_STGCN_CLASSES, *PAIR_SCENE_PRECURSOR_CLASSES)
    assert len(PRECURSOR_CLASSES) == 8

    # AST check: sentinel/patterns/stgcn.py and manifest.py must NEVER import sentinel.faces
    root = Path(__file__).resolve().parent.parent
    _assert_no_face_imports(root / "sentinel" / "patterns" / "stgcn.py")
    _assert_no_face_imports(root / "sentinel" / "patterns" / "manifest.py")


def test_causal_temporal_conv_has_zero_future_leakage():
    net = CausalSTGCNNet(in_channels=3, hidden_channels=16)
    net.eval()

    x_a = torch.randn(1, STGCN_TEMPORAL_WINDOW, 17, 3)
    x_b = x_a.clone()
    # Mutate ONLY future frames t >= 12
    x_b[:, 12:, :, :] = torch.randn_like(x_b[:, 12:, :, :]) * 50.0

    p_a = torch.randn(2, STGCN_TEMPORAL_WINDOW, 8)
    p_b = p_a.clone()
    p_b[:, 12:, :] = torch.randn_like(p_b[:, 12:, :]) * 50.0

    with torch.no_grad():
        solo_a, pair_a = net.forward_sequence(x_a, p_a)
        solo_b, pair_b = net.forward_sequence(x_b, p_b)

    assert solo_a.shape == (1, STGCN_TEMPORAL_WINDOW, 5)
    assert pair_a.shape == (2, STGCN_TEMPORAL_WINDOW, 3)
    # All causal predictions at t < 12 MUST be mathematically identical!
    assert torch.allclose(solo_a[:, :12, :], solo_b[:, :12, :], atol=1e-6)
    assert torch.allclose(pair_a[:, :12, :], pair_b[:, :12, :], atol=1e-6)


def test_forecaster_reserves_vram_ledger_and_emits_calm_output():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    forecaster = CausalSTGCNForecaster(
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=32,
        require_cuda=False,
        allow_untrained=True,
    )
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 32
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0

    kp_seq = np.zeros((2, 16, 17, 3), dtype=np.float32)
    # Person 0 stationary, Person 1 moving wrists rapidly
    kp_seq[:, :, :, 2] = 0.9
    kp_seq[1, 8:, 9:11, 0] = np.linspace(0.0, 0.5, 8)[:, None]

    pair_seq = np.zeros((1, 16, 8), dtype=np.float32)
    pair_seq[0, :, 2] = np.linspace(2.5, 0.6, 16)
    pair_seq[0, :, 3] = 1.4
    pair_seq[0, :, 7] = 2.0 / 12.0

    out = forecaster.forecast(camera_id=1, keypoints_sequence=kp_seq, pair_features=pair_seq, ts=100.0)
    assert set(out.scores.keys()) == set(PRECURSOR_CLASSES)
    assert len(out.scores) == 8
    assert all(0.0 <= v <= 1.0 for v in out.scores.values())
    assert 0.2 <= out.time_to_contact_s <= 6.0
    assert out.epistemic_sd >= 0.0
    # Privacy: never exposes track IDs or banned words
    dumped = str(out).lower()
    for banned in ("track_id", "viol" + "ent", "assa" + "ult", "weap" + "onized"):
        assert banned not in dumped

    forecaster.close()
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0


def test_forecaster_cuda_if_available():
    if not torch.cuda.is_available():
        pytest.skip("CUDA required for GPU ST-GCN test")
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    forecaster = CausalSTGCNForecaster(
        device="cuda:0",
        vram_ledger=ledger,
        vram_budget_mb=32,
        allow_untrained=True,
    )
    kp = np.random.default_rng(1).normal(size=(2, 12, 17, 3)).astype(np.float32)
    pf = np.random.default_rng(2).normal(size=(1, 12, 8)).astype(np.float32)
    out = forecaster.forecast(camera_id=2, keypoints_sequence=kp, pair_features=pf, ts=200.0)
    assert out.device.startswith("cuda")
    assert len(out.scores) == 8
    forecaster.close()
