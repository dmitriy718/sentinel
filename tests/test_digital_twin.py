"""Unit tests for 3D Digital Twin & Planar Homography Calibration."""

import numpy as np
import pytest

from sentinel.services.digital_twin import HomographyCalibrator


def test_homography_dlt_computation():
    # Define a known perspective warp
    # Source image corners (e.g. 1920x1080)
    src_points = [
        [0.0, 0.0],
        [1920.0, 0.0],
        [1920.0, 1080.0],
        [0.0, 1080.0],
    ]
    # Target floor plan metric coordinates (meters: [X, Y])
    dst_points = [
        [0.0, 10.0],
        [20.0, 10.0],
        [15.0, 0.0],
        [5.0, 0.0],
    ]

    h_matrix = HomographyCalibrator.compute_homography_dlt(src_points, dst_points)
    assert isinstance(h_matrix, np.ndarray)
    assert h_matrix.shape == (3, 3)

    # Test projection accuracy on all 4 corners
    for src, dst in zip(src_points, dst_points):
        proj_x, proj_y = HomographyCalibrator.project_point(h_matrix, (src[0], src[1]))
        assert abs(proj_x - dst[0]) < 1e-3
        assert abs(proj_y - dst[1]) < 1e-3


def test_project_bbox_feet():
    # Identity homography mapping
    h_identity = np.eye(3, dtype=np.float64)
    bbox = [100.0, 200.0, 300.0, 800.0]  # [x_min, y_min, x_max, y_max]

    feet_x, feet_y = HomographyCalibrator.project_bbox_feet(h_identity, bbox)
    # Expected feet position: ((100+300)/2, 800) = (200.0, 800.0)
    assert feet_x == 200.0
    assert feet_y == 800.0


def test_homography_insufficient_points():
    with pytest.raises(ValueError, match="at least 4 point correspondences"):
        HomographyCalibrator.compute_homography_dlt(
            [[0, 0], [10, 0], [10, 10]],
            [[0, 0], [10, 0], [10, 10]],
        )
