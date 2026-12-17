"""Metric monocular depth calibration, PnP 3D deprojection & ORT CUDA runner (F4.06)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import time
from typing import Any

import cv2
import numpy as np

from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT, VRAMLedger
from sentinel.inference.ort_cuda import ensure_gpu_session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CameraIntrinsics:
    """Pinhole intrinsics for metric 3D deprojection."""

    fx: float
    fy: float
    cx: float
    cy: float

    def matrix(self) -> np.ndarray:
        return np.array(
            [
                [self.fx, 0.0, self.cx],
                [0.0, self.fy, self.cy],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )


def fit_affine_metric_scale(
    relative_depths: np.ndarray,
    metric_ground_truths: np.ndarray,
) -> tuple[float, float, float]:
    """Fit ``z_metric = a * z_rel + b`` via least squares and return ``(a, b, rmse_m)``."""
    rel = np.asarray(relative_depths, dtype=np.float64).reshape(-1)
    gt = np.asarray(metric_ground_truths, dtype=np.float64).reshape(-1)
    if rel.size < 2 or rel.size != gt.size:
        raise ValueError("Need at least 2 matching relative/metric depth pairs")
    design = np.column_stack([rel, np.ones_like(rel)])
    coeffs, _, _, _ = np.linalg.lstsq(design, gt, rcond=None)
    a, b = float(coeffs[0]), float(coeffs[1])
    if a <= 0.0:
        a = max(1e-4, float(np.median(gt) / max(1e-4, np.median(rel))))
        b = float(np.median(gt - a * rel))
    pred = a * rel + b
    rmse = float(np.sqrt(np.mean((pred - gt) ** 2)))
    return a, b, rmse


def solve_camera_pose_pnp(
    object_points_m: np.ndarray,
    image_points_px: np.ndarray,
    intrinsics: CameraIntrinsics,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Recover extrinsic camera pose `(R, t)` from 3D->2D correspondences via PnP."""
    obj = np.asarray(object_points_m, dtype=np.float64).reshape(-1, 3)
    img = np.asarray(image_points_px, dtype=np.float64).reshape(-1, 2)
    if obj.shape[0] < 4 or obj.shape[0] != img.shape[0]:
        raise ValueError("solvePnP requires at least 4 3D<->2D point correspondences")
    k_mat = intrinsics.matrix()
    dist = np.zeros((4, 1), dtype=np.float64)
    pnp_flag = (
        cv2.SOLVEPNP_SQPNP
        if obj.shape[0] < 6 and hasattr(cv2, "SOLVEPNP_SQPNP")
        else cv2.SOLVEPNP_ITERATIVE
    )
    ok, rvec, tvec = cv2.solvePnP(obj, img, k_mat, dist, flags=pnp_flag)
    if not ok:
        raise RuntimeError("solvePnP failed to converge for calibration points")
    r_mat, _ = cv2.Rodrigues(rvec)
    projected, _ = cv2.projectPoints(obj, rvec, tvec, k_mat, dist)
    reproj_err = np.linalg.norm(projected.reshape(-1, 2) - img, axis=1)
    return r_mat, tvec.reshape(3), float(np.sqrt(np.mean(reproj_err ** 2)))


def pixel_depth_to_world_xyz(
    u: float,
    v: float,
    metric_z_m: float,
    intrinsics: CameraIntrinsics,
    *,
    r_mat: np.ndarray | None = None,
    tvec: np.ndarray | None = None,
) -> tuple[float, float, float]:
    """Deproject ``(u, v, metric_z_m)`` into camera or world ``(X, Y, Z)`` meters."""
    z_val = max(0.05, float(metric_z_m))
    x_cam = (float(u) - intrinsics.cx) * z_val / max(1e-6, intrinsics.fx)
    y_cam = (float(v) - intrinsics.cy) * z_val / max(1e-6, intrinsics.fy)
    p_cam = np.array([x_cam, y_cam, z_val], dtype=np.float64)
    if r_mat is not None and tvec is not None:
        p_world = np.asarray(r_mat, dtype=np.float64).T @ (p_cam - np.asarray(tvec, dtype=np.float64).reshape(3))
        return float(p_world[0]), float(p_world[1]), float(p_world[2])
    return float(p_cam[0]), float(p_cam[1]), float(p_cam[2])


class DepthEstimationStage:
    """Throttled <= 2 Hz GPU metric depth estimator strictly bound to ``CUDAExecutionProvider``."""

    def __init__(
        self,
        *,
        session: Any = None,
        model_path: str = "depth_anything_v2_vits.onnx",
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 48,
        min_interval_s: float = 0.5,
        input_hw: tuple[int, int] = (252, 252),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self.min_interval_s = max(0.0, float(min_interval_s))
        self.input_hw = (int(input_hw[0]), int(input_hw[1]))
        self._clock = clock
        self._session = ensure_gpu_session(session, model_path) if session is not None else None
        self._reserved_tag = "depth_anything_v2"
        self._reserved_mb = 0
        if self._session is not None and self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(SLOT_RISK_FORENSIC_ORT, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb
        self._cache: dict[int, tuple[float, np.ndarray]] = {}

    def estimate_metric_depth(
        self,
        camera_id: int,
        frame_bgr: np.ndarray,
        *,
        scale_a: float = 1.0,
        scale_b: float = 0.0,
        force: bool = False,
    ) -> np.ndarray | None:
        if self._session is None:
            return None
        cam = int(camera_id)
        now = float(self._clock())
        cached = self._cache.get(cam)
        if not force and cached is not None and (now - cached[0]) < self.min_interval_s:
            return cached[1]

        ih, iw = self.input_hw
        resized = cv2.resize(frame_bgr, (iw, ih), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        nchw = np.transpose(rgb, (2, 0, 1))[None, ...]
        inp_name = self._session.get_inputs()[0].name
        raw_out = self._session.run(None, {inp_name: nchw})[0]
        rel = np.squeeze(np.asarray(raw_out, dtype=np.float32))
        metric = np.clip(scale_a * rel + scale_b, 0.05, 200.0).astype(np.float32)
        self._cache[cam] = (now, metric)
        return metric

    def close(self) -> None:
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_RISK_FORENSIC_ORT, self._reserved_tag)
            self._reserved_mb = 0
