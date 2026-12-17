"""Sentinel 4.0 Task 10 tests (F4.08): CrossCamPredictor exit handover forecasting & isolation."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from sentinel.services.crosscam_predictor import CrossCamPredictor
from sentinel.services.reid import CrossCameraHandoverManager


def test_crosscam_predictor_exit_trajectory_and_isolation():
    src = (Path(__file__).resolve().parent.parent / "sentinel" / "services" / "crosscam_predictor.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")

    mgr = CrossCameraHandoverManager()
    mgr.set_topology_edge(1, 2, min_transit_seconds=2.0, max_transit_seconds=8.0)
    mgr.set_topology_edge(1, 3, min_transit_seconds=5.0, max_transit_seconds=15.0)
    predictor = CrossCamPredictor(mgr)

    # Center-frame stationary subject -> quiet, predicts 0 handovers
    center_preds = predictor.predict_handover(
        camera_id=1, centroid_xy=(0.5, 0.5), velocity_xy=(0.0, 0.0)
    )
    assert center_preds == []

    # Train empirical preference for cam 1 -> cam 2
    predictor.observe_handover(1, 2, elapsed_s=4.5)
    predictor.observe_handover(1, 2, elapsed_s=5.0)

    # Subject near right boundary moving right -> predicts cam 2 above cam 3 calmly
    exit_preds = predictor.predict_handover(
        camera_id=1, centroid_xy=(0.94, 0.5), velocity_xy=(0.12, 0.0)
    )
    assert len(exit_preds) == 2
    assert exit_preds[0].target_camera_id == 2
    assert exit_preds[0].probability > exit_preds[1].probability
    assert 2.0 <= exit_preds[0].eta_min_s <= exit_preds[0].eta_max_s <= 8.0


@pytest.mark.asyncio
async def test_reid_predict_handover_endpoint_tenant_scoped(authed_client):
    # Configure topology edge 1 -> 2 for tenant 1
    topo = await authed_client.post(
        "/api/reid/topology",
        json={"from_camera_id": 1, "to_camera_id": 2, "min_transit_seconds": 1.0, "max_transit_seconds": 10.0},
    )
    assert topo.status_code == 200

    res = await authed_client.post(
        "/api/reid/predict-handover",
        json={"camera_id": 1, "centroid_xy": [0.95, 0.5], "velocity_xy": [0.15, 0.0]},
    )
    assert res.status_code == 200
    preds = res.json()["predictions"]
    assert len(preds) >= 1
    assert preds[0]["target_camera_id"] == 2
    assert "prewarm_window_s" in preds[0]

    # Missing / non-owned camera returns 404
    missing = await authed_client.post(
        "/api/reid/predict-handover",
        json={"camera_id": 9999, "centroid_xy": [0.95, 0.5], "velocity_xy": [0.15, 0.0]},
    )
    assert missing.status_code == 404
