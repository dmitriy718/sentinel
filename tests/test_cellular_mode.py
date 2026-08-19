"""Unit tests for Low-Bandwidth Cellular Mode Service."""

import datetime
import numpy as np

from sentinel.models.cellular import CellularModeConfig
from sentinel.services.cellular_mode import CellularModeManager


def test_micro_thumbnail_generation():
    # 720p synthetic frame
    img = np.random.randint(0, 255, (720, 1280, 3), dtype=np.uint8)

    thumb_bytes = CellularModeManager.generate_micro_thumbnail(img, max_dim=120, quality=50)
    assert len(thumb_bytes) > 0
    # Standard 120px micro-thumbnail should be under 10KB
    assert len(thumb_bytes) < 15000
    # Verify JPEG magic bytes
    assert thumb_bytes[:2] == b"\xff\xd8"


def test_sync_window_logic():
    # Regular daytime window: 02:00 -> 05:00 UTC
    cfg1 = CellularModeConfig(sync_window_start_hour_utc=2, sync_window_end_hour_utc=5)
    t_inside = datetime.datetime(2026, 8, 18, 3, 30, tzinfo=datetime.timezone.utc)
    t_outside = datetime.datetime(2026, 8, 18, 8, 00, tzinfo=datetime.timezone.utc)

    assert CellularModeManager.is_in_sync_window(cfg1, t_inside) is True
    assert CellularModeManager.is_in_sync_window(cfg1, t_outside) is False

    # Midnight spanning window: 22:00 -> 04:00 UTC
    cfg2 = CellularModeConfig(sync_window_start_hour_utc=22, sync_window_end_hour_utc=4)
    t_night = datetime.datetime(2026, 8, 18, 23, 15, tzinfo=datetime.timezone.utc)
    t_early = datetime.datetime(2026, 8, 18, 2, 45, tzinfo=datetime.timezone.utc)
    t_day = datetime.datetime(2026, 8, 18, 14, 00, tzinfo=datetime.timezone.utc)

    assert CellularModeManager.is_in_sync_window(cfg2, t_night) is True
    assert CellularModeManager.is_in_sync_window(cfg2, t_early) is True
    assert CellularModeManager.is_in_sync_window(cfg2, t_day) is False


def test_calculate_efficiency():
    stats = CellularModeManager.calculate_efficiency(
        monthly_bytes_used=50 * 1024 * 1024,  # 50MB used
        total_events_processed=500,  # 500 events
        avg_raw_clip_mb=10.0,  # 5GB raw video
    )
    assert stats["monthly_bytes_used"] == 50 * 1024 * 1024
    assert stats["theoretical_raw_bytes"] == 500 * 10 * 1024 * 1024
    assert stats["bandwidth_reduction_pct"] > 98.0
