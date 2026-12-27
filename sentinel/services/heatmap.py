"""Heatmap service — accumulates detection centroids into grid cells."""

from __future__ import annotations

import logging
import math

import redis as redis_lib


logger = logging.getLogger("sentinel.services.heatmap")

GRID_ROWS = 20
GRID_COLS = 20
REDIS_KEY_PREFIX = "sentinel:heatmap"
FLUSH_INTERVAL_MINUTES = 15


def _decode_heatmap_field(raw_field: bytes | str) -> tuple[int, int]:
    text = raw_field.decode("utf-8") if isinstance(raw_field, (bytes, bytearray)) else str(raw_field)
    row_text, col_text = text.split(":", 1)
    return int(row_text), int(col_text)


def record_detection(
    r: redis_lib.Redis,
    tenant_id: int,
    camera_id: int,
    cx_norm: float,
    cy_norm: float,
) -> None:
    """Record a detection centroid into the Redis heatmap accumulator.

    cx_norm, cy_norm are normalized 0-1 coordinates.
    """
    if not (math.isfinite(cx_norm) and math.isfinite(cy_norm)):
        return
    row = max(0, min(GRID_ROWS - 1, int(cy_norm * GRID_ROWS)))
    col = max(0, min(GRID_COLS - 1, int(cx_norm * GRID_COLS)))
    key = f"{REDIS_KEY_PREFIX}:{tenant_id}:{camera_id}"
    field = f"{row}:{col}"
    try:
        pipe = r.pipeline(transaction=False)
        pipe.hincrby(key, field, 1)
        pipe.expire(key, 86400)
        pipe.execute()
    except Exception:
        pass


def flush_to_grid(
    r: redis_lib.Redis, tenant_id: int, camera_id: int
) -> list[list[int]] | None:
    """Read accumulated heatmap data from Redis and return as a 2D grid.

    Returns None if no data exists. Clears Redis keys after reading.
    """
    grid = [[0] * GRID_COLS for _ in range(GRID_ROWS)]
    key = f"{REDIS_KEY_PREFIX}:{tenant_id}:{camera_id}"
    try:
        with r.pipeline(transaction=True) as pipe:
            pipe.hgetall(key)
            pipe.delete(key)
            values, _ = pipe.execute()
    except Exception:
        logger.exception("Failed to flush heatmap for camera %s", camera_id)
        return None

    if not values:
        return None
    for raw_field, raw_value in values.items():
        try:
            row, col = _decode_heatmap_field(raw_field)
            if 0 <= row < GRID_ROWS and 0 <= col < GRID_COLS:
                grid[row][col] = int(raw_value)
        except (UnicodeDecodeError, ValueError):
            logger.warning("Ignored malformed heatmap field %r", raw_field)

    return grid


def get_current_heatmap(
    r: redis_lib.Redis, tenant_id: int, camera_id: int
) -> list[list[int]]:
    """Read current heatmap accumulator without clearing (for live preview)."""
    grid = [[0] * GRID_COLS for _ in range(GRID_ROWS)]

    key = f"{REDIS_KEY_PREFIX}:{tenant_id}:{camera_id}"
    try:
        values = r.hgetall(key)
    except Exception:
        logger.exception("Failed to read heatmap for camera %s", camera_id)
        return grid
    for raw_field, raw_value in values.items():
        try:
            row, col = _decode_heatmap_field(raw_field)
            if 0 <= row < GRID_ROWS and 0 <= col < GRID_COLS:
                grid[row][col] = int(raw_value)
        except (UnicodeDecodeError, ValueError):
            logger.warning("Ignored malformed heatmap field %r", raw_field)

    return grid
