"""Tests for heatmap service — detection recording, flushing, live preview."""

import fakeredis
import pytest

from sentinel.services.heatmap import (
    GRID_COLS,
    GRID_ROWS,
    flush_to_grid,
    get_current_heatmap,
    record_detection,
)


@pytest.fixture
def redis():
    return fakeredis.FakeRedis()


# --- record_detection ---

def test_detection_at_center(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.5, cy_norm=0.5)
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    row = int(0.5 * GRID_ROWS)
    col = int(0.5 * GRID_COLS)
    assert grid[row][col] == 1


def test_detection_at_origin(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.0, cy_norm=0.0)
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    assert grid[0][0] == 1


def test_detection_boundary_clamping(redis):
    # 1.0 should clamp to GRID-1
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=1.0, cy_norm=1.0)
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    assert grid[GRID_ROWS - 1][GRID_COLS - 1] == 1


def test_detection_bottom_right_corner(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.99, cy_norm=0.99)
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    row = min(int(0.99 * GRID_ROWS), GRID_ROWS - 1)
    col = min(int(0.99 * GRID_COLS), GRID_COLS - 1)
    assert grid[row][col] == 1


def test_multiple_detections_increment(redis):
    for _ in range(5):
        record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.5, cy_norm=0.5)
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    row = int(0.5 * GRID_ROWS)
    col = int(0.5 * GRID_COLS)
    assert grid[row][col] == 5


# --- flush_to_grid ---

def test_flush_returns_grid(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.5, cy_norm=0.5)
    grid = flush_to_grid(redis, tenant_id=1, camera_id=1)
    assert grid is not None
    assert len(grid) == GRID_ROWS
    assert len(grid[0]) == GRID_COLS


def test_flush_clears_data(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.5, cy_norm=0.5)
    flush_to_grid(redis, tenant_id=1, camera_id=1)
    # After flush, data should be gone
    second = flush_to_grid(redis, tenant_id=1, camera_id=1)
    assert second is None


def test_flush_no_data_returns_none(redis):
    assert flush_to_grid(redis, tenant_id=1, camera_id=99) is None


# --- get_current_heatmap ---

def test_get_current_does_not_clear(redis):
    record_detection(redis, tenant_id=1, camera_id=1, cx_norm=0.5, cy_norm=0.5)
    grid1 = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    grid2 = get_current_heatmap(redis, tenant_id=1, camera_id=1)
    row = int(0.5 * GRID_ROWS)
    col = int(0.5 * GRID_COLS)
    assert grid1[row][col] == grid2[row][col] == 1


def test_get_current_empty_camera(redis):
    grid = get_current_heatmap(redis, tenant_id=1, camera_id=99)
    total = sum(sum(row) for row in grid)
    assert total == 0
