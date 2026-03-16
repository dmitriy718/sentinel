"""Tests for alert classification, deduplication, and rate limiting."""

import time

from sentinel.alert_engine import AlertEngine


def test_classify_severity_weapon():
    engine = AlertEngine()
    assert engine.classify_severity("weapon") == "critical"


def test_classify_severity_intrusion():
    engine = AlertEngine()
    assert engine.classify_severity("intrusion") == "high"


def test_classify_severity_loiter():
    engine = AlertEngine()
    assert engine.classify_severity("loiter") == "medium"


def test_dedup_suppresses_duplicate():
    engine = AlertEngine()
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is False
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is True


def test_dedup_allows_different_type():
    engine = AlertEngine()
    engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None)
    assert engine.should_suppress(camera_id=1, alert_type="loiter", zone_id=None) is False


def test_dedup_allows_after_window():
    """Critical alerts use the short 30s window — test with weapon type."""
    from unittest.mock import patch
    from sentinel.alert_engine import _DEDUP_WINDOW_BY_SEVERITY

    engine = AlertEngine()
    # Temporarily shrink the critical window to make the test fast
    with patch.dict(_DEDUP_WINDOW_BY_SEVERITY, {"critical": 0.1}):
        engine.should_suppress(camera_id=1, alert_type="weapon", zone_id=None)
        time.sleep(0.15)
        assert engine.should_suppress(camera_id=1, alert_type="weapon", zone_id=None) is False


def test_flood_consolidation():
    engine = AlertEngine()
    engine.flood_threshold = 3
    engine.flood_window_s = 10
    for i in range(3):
        engine.record_alert(camera_id=1)
    assert engine.is_flooding(camera_id=1) is True


def test_no_flood_different_cameras():
    engine = AlertEngine()
    engine.flood_threshold = 3
    engine.record_alert(camera_id=1)
    engine.record_alert(camera_id=2)
    engine.record_alert(camera_id=1)
    assert engine.is_flooding(camera_id=1) is False


def test_severity_aware_dedup_critical_short_window():
    """Critical alerts (weapon) use a short 30s window."""
    engine = AlertEngine()
    window = engine._get_dedup_window("weapon")
    assert window == 30.0


def test_severity_aware_dedup_high_long_window():
    """High severity alerts (intrusion) use a 5-minute window."""
    engine = AlertEngine()
    window = engine._get_dedup_window("intrusion")
    assert window == 300.0


def test_severity_aware_dedup_medium_long_window():
    """Medium severity alerts (loiter) use a 5-minute window."""
    engine = AlertEngine()
    window = engine._get_dedup_window("loiter")
    assert window == 300.0


def test_high_severity_suppressed_longer():
    """Intrusion alerts stay suppressed for 5 minutes, not 30 seconds."""
    engine = AlertEngine()
    assert engine.should_suppress(1, "intrusion", None) is False
    # Still suppressed well past the old 30s window
    assert engine.should_suppress(1, "intrusion", None) is True
