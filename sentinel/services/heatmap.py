"""Heatmap service — accumulates detection centroids into grid cells."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import redis as redis_lib

from sentinel.config import SentinelConfig

logger = logging.getLogger("sentinel.services.heatmap")

GRID_ROWS = 20
GRID_COLS = 20
REDIS_KEY_PREFIX = "sentinel:heatmap"
FLUSH_INTERVAL_MINUTES = 15


def record_detection(
    r: redis_lib.Redis,
    camera_id: int,
    cx_norm: float,
    cy_norm: float,
) -> None:
    """Record a detection centroid into the Redis heatmap accumulator.

    cx_norm, cy_norm are normalized 0-1 coordinates.
    """
    row = min(int(cy_norm * GRID_ROWS), GRID_ROWS - 1)
    col = min(int(cx_norm * GRID_COLS), GRID_COLS - 1)
    cell_key = f"{REDIS_KEY_PREFIX}:{camera_id}:{row}:{col}"
    try:
        r.incr(cell_key)
        r.expire(cell_key, 86400)  # expire after 24h if not flushed
    except Exception:
        pass


def flush_to_grid(r: redis_lib.Redis, camera_id: int) -> list[list[int]] | None:
    """Read accumulated heatmap data from Redis and return as a 2D grid.

    Returns None if no data exists. Clears Redis keys after reading.
    """
    grid = [[0] * GRID_COLS for _ in range(GRID_ROWS)]
    total = 0
    keys_to_delete = []

    for row in range(GRID_ROWS):
        for col in range(GRID_COLS):
            key = f"{REDIS_KEY_PREFIX}:{camera_id}:{row}:{col}"
            try:
                val = r.get(key)
                if val is not None:
                    count = int(val)
                    grid[row][col] = count
                    total += count
                    keys_to_delete.append(key)
            except Exception:
                pass

    if total == 0:
        return None

    if keys_to_delete:
        try:
            r.delete(*keys_to_delete)
        except Exception:
            pass

    return grid


def get_current_heatmap(r: redis_lib.Redis, camera_id: int) -> list[list[int]]:
    """Read current heatmap accumulator without clearing (for live preview)."""
    grid = [[0] * GRID_COLS for _ in range(GRID_ROWS)]

    for row in range(GRID_ROWS):
        for col in range(GRID_COLS):
            key = f"{REDIS_KEY_PREFIX}:{camera_id}:{row}:{col}"
            try:
                val = r.get(key)
                if val is not None:
                    grid[row][col] = int(val)
            except Exception:
                pass

    return grid
