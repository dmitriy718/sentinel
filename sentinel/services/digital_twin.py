"""3D Digital Twin and Floor Plan Homography Calibration Service."""

from __future__ import annotations

import json
import logging
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.camera import Camera
from sentinel.models.floor_plan import CameraCalibration, FloorPlan

logger = logging.getLogger("sentinel.services.digital_twin")


class HomographyCalibrator:
    """Computes planar homography matrices and maps 2D camera coordinates to facility blueprints."""

    @staticmethod
    def compute_homography_dlt(
        src_points: list[list[float]] | Any,
        dst_points: list[list[float]] | Any,
    ) -> Any:
        """
        Compute 3x3 homography matrix H mapping src_points to dst_points using
        Direct Linear Transformation (DLT) with Singular Value Decomposition (SVD).
        Requires at least 4 non-collinear point correspondences.
        """
        if np is None:
            raise RuntimeError("NumPy is required for homography calibration")
        src = np.asarray(src_points, dtype=np.float64)
        dst = np.asarray(dst_points, dtype=np.float64)

        if len(src) < 4 or len(dst) < 4:
            raise ValueError("Direct Linear Transformation requires at least 4 point correspondences")
        if len(src) != len(dst):
            raise ValueError("src_points and dst_points must have the same length")
        if src.ndim != 2 or src.shape[1] != 2 or dst.ndim != 2 or dst.shape[1] != 2:
            raise ValueError("src_points and dst_points must be N x 2 coordinate arrays")
        if not np.all(np.isfinite(src)) or not np.all(np.isfinite(dst)):
            raise ValueError("Calibration points must be finite numbers")
        if np.linalg.matrix_rank(src - src.mean(axis=0)) < 2:
            raise ValueError("src_points are collinear or degenerate")
        if np.linalg.matrix_rank(dst - dst.mean(axis=0)) < 2:
            raise ValueError("dst_points are collinear or degenerate")

        n = len(src)
        a_matrix = np.zeros((2 * n, 9), dtype=np.float64)

        for i in range(n):
            x, y = src[i, 0], src[i, 1]
            u, v = dst[i, 0], dst[i, 1]

            a_matrix[2 * i] = [-x, -y, -1.0, 0.0, 0.0, 0.0, x * u, y * u, u]
            a_matrix[2 * i + 1] = [0.0, 0.0, 0.0, -x, -y, -1.0, x * v, y * v, v]

        # Singular Value Decomposition
        _, _, v_trans = np.linalg.svd(a_matrix)
        h = v_trans[-1].reshape((3, 3))

        # Reject degenerate homography solutions
        if not np.all(np.isfinite(h)) or abs(h[2, 2]) <= 1e-12:
            raise ValueError("Degenerate homography matrix (check point correspondences)")
        h = h / h[2, 2]
        if abs(float(np.linalg.det(h))) <= 1e-12:
            raise ValueError("Singular homography matrix (check point correspondences)")

        return h

    @staticmethod
    def project_point(h_matrix: Any, point: tuple[float, float]) -> tuple[float, float]:
        """Project a 2D camera point (u, v) onto floor plan (X, Y) using homography matrix."""
        if np is not None:
            h = np.asarray(h_matrix, dtype=np.float64)
            pt_homogeneous = np.array([point[0], point[1], 1.0], dtype=np.float64)
            projected = h @ pt_homogeneous

            if abs(projected[2]) < 1e-12:
                return float(projected[0]), float(projected[1])

            return float(projected[0] / projected[2]), float(projected[1] / projected[2])

        # Pure Python fallback
        h = h_matrix
        x = h[0][0] * point[0] + h[0][1] * point[1] + h[0][2]
        y = h[1][0] * point[0] + h[1][1] * point[1] + h[1][2]
        w = h[2][0] * point[0] + h[2][1] * point[1] + h[2][2]
        if abs(w) < 1e-12:
            return float(x), float(y)
        return float(x / w), float(y / w)

    @classmethod
    def project_bbox_feet(
        cls, h_matrix: Any, bbox: list[float]
    ) -> tuple[float, float]:
        """
        Project bottom-center of bounding box [x_min, y_min, x_max, y_max]
        (representing object ground contact point / feet position) onto floor plan coordinates.
        """
        x_min, _, x_max, y_max = bbox
        feet_u = (x_min + x_max) / 2.0
        feet_v = y_max
        return cls.project_point(h_matrix, (feet_u, feet_v))


class DigitalTwinService:
    """Service managing floor plan calibrations and multi-camera spatial track aggregation."""

    def __init__(self) -> None:
        self.calibrator = HomographyCalibrator()

    async def calibrate_camera(
        self,
        db: AsyncSession,
        tenant_id: int,
        camera_id: int,
        floor_plan_id: int,
        points_mapping: list[dict[str, list[float]]],
        camera_position_xyz: list[float] | None = None,
    ) -> CameraCalibration:
        """
        Calibrate camera homography with floor plan and persist to database.
        points_mapping structure: [{"src": [u, v], "dst": [X, Y]}, ...]
        """
        cam = await db.scalar(
            select(Camera).where(
                Camera.id == camera_id,
                Camera.tenant_id == tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
        if cam is None:
            raise ValueError("Camera not found for tenant")
        fp = await db.scalar(
            select(FloorPlan).where(
                FloorPlan.id == floor_plan_id,
                FloorPlan.tenant_id == tenant_id,
            )
        )
        if fp is None:
            raise ValueError("Floor plan not found for tenant")

        src_pts = [p["src"] for p in points_mapping]
        dst_pts = [p["dst"] for p in points_mapping]

        h_matrix = self.calibrator.compute_homography_dlt(src_pts, dst_pts)
        h_matrix_list = h_matrix.tolist()

        # Check existing calibration
        res = await db.execute(
            select(CameraCalibration).where(
                CameraCalibration.tenant_id == tenant_id,
                CameraCalibration.camera_id == camera_id,
                CameraCalibration.floor_plan_id == floor_plan_id,
            )
        )
        calib = res.scalar_one_or_none()

        if not calib:
            calib = CameraCalibration(
                tenant_id=tenant_id,
                camera_id=camera_id,
                floor_plan_id=floor_plan_id,
                homography_matrix_json=json.dumps(h_matrix_list),
                camera_position_xyz=json.dumps(camera_position_xyz) if camera_position_xyz else None,
                points_mapping_json=json.dumps(points_mapping),
                is_calibrated=True,
            )
            db.add(calib)
        else:
            calib.homography_matrix_json = json.dumps(h_matrix_list)
            calib.points_mapping_json = json.dumps(points_mapping)
            if camera_position_xyz:
                calib.camera_position_xyz = json.dumps(camera_position_xyz)
            calib.is_calibrated = True

        await db.commit()
        await db.refresh(calib)
        return calib

    async def get_calibrations_for_floor_plan(
        self, db: AsyncSession, tenant_id: int, floor_plan_id: int
    ) -> list[CameraCalibration]:
        res = await db.execute(
            select(CameraCalibration).where(
                CameraCalibration.tenant_id == tenant_id,
                CameraCalibration.floor_plan_id == floor_plan_id,
            )
        )
        return list(res.scalars().all())


global_digital_twin_service = DigitalTwinService()
