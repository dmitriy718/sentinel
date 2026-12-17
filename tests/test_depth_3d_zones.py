"""Sentinel 4.0 Task 8 tests (F4.06): Metric depth calibration, PnP 3D deprojection & volumetric zones."""

from __future__ import annotations

import numpy as np
import pytest

from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT, VRAMLedger
from sentinel.inference.depth_stage import (
    CameraIntrinsics,
    DepthEstimationStage,
    fit_affine_metric_scale,
    pixel_depth_to_world_xyz,
    solve_camera_pose_pnp,
)
from sentinel.inference.zones import point_in_3d_zone


def test_affine_metric_calibration_and_pnp_deprojection():
    rel = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
    gt = np.array([2.5, 4.5, 6.5, 8.5], dtype=np.float32)  # exact z = 2.0 * rel + 0.5
    a, b, rmse = fit_affine_metric_scale(rel, gt)
    assert abs(a - 2.0) < 1e-4
    assert abs(b - 0.5) < 1e-4
    assert rmse < 1e-4

    intrinsics = CameraIntrinsics(fx=800.0, fy=800.0, cx=640.0, cy=360.0)
    # 4 coplanar calibration markers on ground plane z=0
    obj_pts = np.array(
        [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [2.0, 3.0, 0.0], [0.0, 3.0, 0.0], [1.0, 1.5, 0.5]],
        dtype=np.float64,
    )
    # Synthetic pinhole projection from camera shifted at (0, 0, -5)
    img_pts = np.column_stack(
        [
            800.0 * (obj_pts[:, 0] / (obj_pts[:, 2] + 5.0)) + 640.0,
            800.0 * (obj_pts[:, 1] / (obj_pts[:, 2] + 5.0)) + 360.0,
        ]
    )
    rot_m, tvec, reproj = solve_camera_pose_pnp(obj_pts, img_pts, intrinsics)
    assert reproj < 1.0
    xyz = pixel_depth_to_world_xyz(640.0, 360.0, 5.0, intrinsics, r_mat=rot_m, tvec=tvec)
    assert len(xyz) == 3
    assert all(np.isfinite(xyz))


def test_depth_stage_throttles_calmly_and_enforces_gpu_session():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    calls = []

    class _CpuSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

    with pytest.raises(RuntimeError, match="CUDAExecutionProvider"):
        DepthEstimationStage(session=_CpuSession(), vram_ledger=ledger)

    class _CudaFakeSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "image"})()]

        def run(self, _out, feeds):
            calls.append(feeds)
            return [np.full((1, 1, 8, 8), 2.0, dtype=np.float32)]

    clock = [100.0]
    stage = DepthEstimationStage(
        session=_CudaFakeSession(),
        vram_ledger=ledger,
        vram_budget_mb=48,
        min_interval_s=0.5,
        clock=lambda: clock[0],
    )
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 48

    img = np.zeros((16, 16, 3), dtype=np.uint8)
    d1 = stage.estimate_metric_depth(1, img, scale_a=2.0, scale_b=0.5)
    assert d1 is not None
    assert float(d1.mean()) == pytest.approx(4.5, rel=1e-3)
    assert len(calls) == 1

    # Inside 0.5s calm interval -> reuses cached map quietly (zero redundant GPU work)
    clock[0] = 100.2
    d2 = stage.estimate_metric_depth(1, img, scale_a=2.0, scale_b=0.5)
    assert d2 is not None and len(calls) == 1

    # After 0.5s -> runs cleanly again
    clock[0] = 100.6
    d3 = stage.estimate_metric_depth(1, img, scale_a=2.0, scale_b=0.5)
    assert d3 is not None and len(calls) == 2

    stage.close()
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0


def test_volumetric_3d_zone_filters_ground_vs_elevated():
    poly = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
    zone_catwalk = {"polygon": poly, "zone_mode": "3d_volumetric", "z_min_m": 2.5, "z_max_m": 5.0}
    zone_2d = {"polygon": poly, "zone_mode": "2d_ground"}

    # Ground-floor person at z=0.5m is OUTSIDE elevated catwalk 3D volume, INSIDE 2D zone
    assert point_in_3d_zone(0.5, 0.5, (1.0, 2.0, 0.5), zone_catwalk) is False
    assert point_in_3d_zone(0.5, 0.5, (1.0, 2.0, 3.2), zone_catwalk) is True
    assert point_in_3d_zone(0.5, 0.5, (1.0, 2.0, 0.5), zone_2d) is True
    # Safe 2D fallback when world_xyz missing on uncalibrated camera
    assert point_in_3d_zone(0.5, 0.5, None, zone_catwalk) is True


@pytest.mark.asyncio
async def test_calibrate_depth_api_persists_affine_scale_and_rmse(authed_client):
    fp = await authed_client.post(
        "/api/digital-twin/floor-plans",
        json={"name": "Lobby", "image_url": "/plans/lobby.png", "width_meters": 20.0, "height_meters": 15.0},
    )
    assert fp.status_code in {200, 201}
    fp_id = fp.json()["id"]

    cal = await authed_client.post(
        "/api/digital-twin/calibrate",
        json={
            "camera_id": 1,
            "floor_plan_id": fp_id,
            "points_mapping": [
                {"src": [0.1, 0.1], "dst": [1.0, 1.0]},
                {"src": [0.9, 0.1], "dst": [10.0, 1.0]},
                {"src": [0.9, 0.9], "dst": [10.0, 10.0]},
                {"src": [0.1, 0.9], "dst": [1.0, 10.0]},
            ],
        },
    )
    assert cal.status_code == 200

    res = await authed_client.post(
        "/api/digital-twin/calibrate-depth",
        json={
            "camera_id": 1,
            "floor_plan_id": fp_id,
            "fx": 900.0,
            "fy": 900.0,
            "cx": 640.0,
            "cy": 360.0,
            "relative_depths": [1.0, 2.0, 4.0],
            "metric_ground_truths_m": [2.2, 4.2, 8.2],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["calibration_valid"] is True
    assert abs(body["depth_scale_a"] - 2.0) < 1e-4
    assert body["residual_rmse_m"] < 1e-4
