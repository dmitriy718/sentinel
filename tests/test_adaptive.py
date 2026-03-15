"""Tests for adaptive learning — normal pattern detection."""

from pathlib import Path

import pytest

from sentinel.inference.adaptive import ActivityBaseline


@pytest.fixture
def baseline(tmp_path: Path):
    return ActivityBaseline(data_dir=str(tmp_path))


def test_no_baseline_initially(baseline):
    assert baseline.has_baseline(camera_id=1) is False
    assert baseline.get_activity_level(camera_id=1) is None


def test_adjust_severity_no_baseline(baseline):
    assert baseline.adjust_severity(1, "medium") == "medium"
    assert baseline.adjust_severity(1, "high") == "high"


def test_record_and_flush(baseline):
    for _ in range(10):
        baseline.record_detection(camera_id=1)
    baseline.flush_hourly_counts()
    assert baseline.has_baseline(1) is False


def test_baseline_with_enough_data(baseline):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    day = now.weekday()
    hour = now.hour

    baseline._history[1][day][hour] = [10, 12, 11, 9, 13, 10, 11]
    baseline._recalculate_baseline()

    assert baseline.has_baseline(1) is True
    stats = baseline._baseline[1][day][hour]
    assert stats["samples"] == 7
    assert 9 < stats["mean"] < 13


def test_activity_level_normal(baseline):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    day = now.weekday()
    hour = now.hour

    baseline._history[1][day][hour] = [10, 10, 10, 10, 10, 10, 10]
    baseline._recalculate_baseline()
    baseline._current_counts[(1, day, hour)] = 10
    assert baseline.get_activity_level(1) == "normal"


def test_activity_level_anomaly(baseline):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    day = now.weekday()
    hour = now.hour

    baseline._history[1][day][hour] = [10, 10, 10, 10, 10, 10, 10]
    baseline._recalculate_baseline()
    baseline._current_counts[(1, day, hour)] = 50
    assert baseline.get_activity_level(1) == "anomaly"


def test_severity_upgrade_during_quiet(baseline):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    day = now.weekday()
    hour = now.hour

    baseline._history[1][day][hour] = [50, 55, 48, 52, 49, 51, 53]
    baseline._recalculate_baseline()
    baseline._current_counts[(1, day, hour)] = 5
    assert baseline.get_activity_level(1) == "quiet"
    assert baseline.adjust_severity(1, "medium") == "high"


def test_severity_downgrade_during_normal(baseline):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    day = now.weekday()
    hour = now.hour

    baseline._history[1][day][hour] = [100, 95, 105, 98, 102, 97, 103]
    baseline._recalculate_baseline()
    baseline._current_counts[(1, day, hour)] = 100
    assert baseline.get_activity_level(1) == "normal"
    assert baseline.adjust_severity(1, "medium") == "low"


def test_baseline_summary(baseline):
    summary = baseline.get_baseline_summary(camera_id=1)
    assert summary["status"] == "insufficient_data"
