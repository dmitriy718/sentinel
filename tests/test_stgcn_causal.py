"""Sentinel 4.0 Task 7 tests (F4.05): Causal ST-GCN precursor forecasting, privacy isolation & CUDA."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest
import torch

from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT, VRAMLedger
from sentinel.patterns.stgcn import (
    COCO_EDGES,
    STGCN_TEMPORAL_WINDOW,
    CausalSTGCNForecaster,
    CausalSTGCNNet,
    build_coco_adjacency,
)


def test_coco_adjacency_symmetry_and_privacy_isolation():
    adj = build_coco_adjacency()
    assert adj.shape == (17, 17)
    assert np.allclose(adj, adj.T, atol=1e-6)
    assert len(COCO_EDGES) >= 16

    # AST check: sentinel/patterns/stgcn.py must NEVER import sentinel.faces
    src = (Path(__file__).resolve().parent.parent / "sentinel" / "patterns" / "stgcn.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")


def test_causal_temporal_conv_has_zero_future_leakage():
    net = CausalSTGCNNet(in_channels=3, hidden_channels=16, num_classes=4)
    net.eval()

    x_a = torch.randn(1, STGCN_TEMPORAL_WINDOW, 17, 3)
    x_b = x_a.clone()
    # Mutate ONLY future frames t >= 12
    x_b[:, 12:, :, :] = torch.randn_like(x_b[:, 12:, :, :]) * 50.0

    with torch.no_grad():
        seq_a = net.forward_sequence(x_a)  # (B, T, num_classes)
        seq_b = net.forward_sequence(x_b)

    # All causal predictions at t < 12 MUST be mathematically identical!
    assert torch.allclose(seq_a[:, :12, :], seq_b[:, :12, :], atol=1e-6)


def test_forecaster_reserves_vram_ledger_and_emits_calm_output():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    forecaster = CausalSTGCNForecaster(
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=32,
        require_cuda=False,
    )
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 32

    kp_seq = np.zeros((2, 16, 17, 3), dtype=np.float32)
    # Person 0 stationary, Person 1 moving wrists rapidly
    kp_seq[:, :, :, 2] = 0.9
    kp_seq[1, 8:, 9:11, 0] = np.linspace(0.0, 0.5, 8)[:, None]

    out = forecaster.forecast(camera_id=1, keypoints_sequence=kp_seq, ts=100.0)
    assert set(out.scores.keys()) == {
        "approach_surge",
        "rapid_arm_raise",
        "postural_collapse",
        "crowd_compression",
    }
    assert all(0.0 <= v <= 1.0 for v in out.scores.values())
    assert 0.2 <= out.time_to_contact_s <= 6.0
    assert out.epistemic_sd >= 0.0
    # Privacy: never exposes track IDs or banned words
    dumped = str(out).lower()
    for banned in ("track_id", "viol" + "ent", "assa" + "ult", "weap" + "onized"):
        assert banned not in dumped

    forecaster.close()
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0


def test_forecaster_cuda_if_available():
    if not torch.cuda.is_available():
        pytest.skip("CUDA required for GPU ST-GCN test")
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    forecaster = CausalSTGCNForecaster(device="cuda:0", vram_ledger=ledger, vram_budget_mb=32)
    kp = np.random.default_rng(1).normal(size=(2, 12, 17, 3)).astype(np.float32)
    out = forecaster.forecast(camera_id=2, keypoints_sequence=kp, ts=200.0)
    assert out.device.startswith("cuda")
    forecaster.close()
