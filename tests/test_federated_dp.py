"""Sentinel 4.0 Task 17 tests (F4.15): DP-FedAvg clipping, noise, privacy accountant & API."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest

from sentinel.federated.dp_fedavg import (
    DPFedAvgCoordinator,
    SiteGradientUpdate,
    clip_l2_vector,
    trimmed_mean_aggregate,
)
from sentinel.patterns import catalog


def test_dp_fedavg_privacy_isolation_clipping_and_budget_exhaustion():
    src = (Path(__file__).resolve().parent.parent / "sentinel" / "federated" / "dp_fedavg.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")

    # Non-allowlisted features must be rejected cleanly
    with pytest.raises(ValueError, match="allowlisted"):
        clip_l2_vector({"face_embedding": 0.5, "approach_speed": 1.0}, max_norm=1.0)

    # Massive adversarial magnitude clipped strictly <= max_norm
    clipped = clip_l2_vector({"approach_speed": 100.0, "min_distance": 100.0}, max_norm=2.0)
    norm = float(np.linalg.norm(clipped))
    assert norm == pytest.approx(2.0, abs=1e-5)

    # Byzantine outlier trimmed cleanly by trimmed mean
    vecs = [np.array([1.0, 0.0]), np.array([1.1, 0.0]), np.array([0.9, 0.0]), np.array([500.0, 500.0])]
    tmean = trimmed_mean_aggregate(vecs, trim_fraction=0.25)
    assert float(tmean[0]) < 2.0 and float(tmean[1]) < 1.0

    # Strict epsilon budget enforcement + minimum quorum requirement
    coord = DPFedAvgCoordinator(
        clip_norm=1.0,
        noise_multiplier=1.2,
        delta_target=1e-5,
        max_epsilon_budget=10.0,
        min_quorum=3,
    )
    updates = [
        SiteGradientUpdate(site_id=f"site-{i}", delta={"approach_speed": 0.2 * (i + 1), "min_distance": -0.1})
        for i in range(3)
    ]
    r1 = coord.aggregate_round(
        pattern="rapid_approach",
        model_id=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        updates=updates,
    )
    assert r1.quorum_count == 3 and r1.epsilon_spent > 0.0
    assert coord.remaining_epsilon < 10.0

    # Refuses quorum < 3
    with pytest.raises(ValueError, match="quorum"):
        coord.aggregate_round(
            pattern="rapid_approach",
            model_id=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            updates=updates[:2],
        )

    # Spend remaining budget until fail-closed exhaustion
    with pytest.raises(RuntimeError, match="Privacy budget"):
        for _ in range(25):
            coord.aggregate_round(
                pattern="rapid_approach",
                model_id=catalog.MODEL_ID,
                scorer_version=catalog.SCORER_VERSION,
                updates=updates,
            )


@pytest.mark.asyncio
async def test_federated_dp_round_api_persistence(authed_client, viewer_client):
    viewer, _ = viewer_client
    denied = await viewer.post(
        "/api/federated/rounds",
        json={
            "pattern": "rapid_approach",
            "updates": [
                {"site_id": "s1", "delta": {"approach_speed": 0.2}},
                {"site_id": "s2", "delta": {"approach_speed": 0.3}},
                {"site_id": "s3", "delta": {"approach_speed": 0.1}},
            ],
        },
    )
    assert denied.status_code == 403

    ok = await authed_client.post(
        "/api/federated/rounds",
        json={
            "pattern": "rapid_approach",
            "updates": [
                {"site_id": "s1", "delta": {"approach_speed": 0.2}},
                {"site_id": "s2", "delta": {"approach_speed": 0.3}},
                {"site_id": "s3", "delta": {"approach_speed": 0.1}},
            ],
        },
    )
    assert ok.status_code == 201
    body = ok.json()
    assert body["quorum_count"] == 3
    assert body["epsilon_spent"] > 0.0

    listed = await authed_client.get("/api/federated/rounds")
    assert listed.status_code == 200 and len(listed.json()["rounds"]) >= 1
