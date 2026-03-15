"""Tests for storage compression and estimates."""

from sentinel.storage.compression import estimate_storage_days


def test_estimate_storage_days():
    result = estimate_storage_days(
        clips_dir="/tmp",
        alerts_per_day=10,
        avg_clip_size_mb=2.0,
    )
    assert result["disk_total_gb"] > 0
    assert result["days_remaining"] > 0
    assert result["daily_estimate_mb"] == 20.0
    assert result["alerts_per_day_assumed"] == 10


def test_estimate_storage_high_alert_rate():
    result = estimate_storage_days(
        clips_dir="/tmp",
        alerts_per_day=100,
        avg_clip_size_mb=5.0,
    )
    assert result["daily_estimate_mb"] == 500.0
    # With more alerts, fewer days remaining
    low_rate = estimate_storage_days("/tmp", alerts_per_day=1)
    assert result["days_remaining"] < low_rate["days_remaining"]
