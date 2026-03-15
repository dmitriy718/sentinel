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
    engine = AlertEngine()
    engine.dedup_window_s = 0.1
    engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None)
    time.sleep(0.15)
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is False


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
