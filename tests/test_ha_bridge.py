"""Unit tests for Home Assistant and Frigate Bridge."""

from sentinel.services.ha_bridge import (
    FrigateEventBuilder,
    HomeAssistantBridgeManager,
    HomeAssistantDiscoveryBuilder,
)


def test_home_assistant_camera_discovery_payloads():
    topics = HomeAssistantDiscoveryBuilder.build_camera_discovery(
        camera_id=1,
        camera_name="Driveway 4K",
        discovery_prefix="homeassistant",
        topic_prefix="sentinel",
        restream_url="rtsp://192.168.1.100:8554/live/1",
    )

    # 5 entity types generated
    assert len(topics) == 5

    # Check motion binary sensor
    motion_topic = "homeassistant/binary_sensor/sentinel_1/motion/config"
    assert motion_topic in topics
    assert topics[motion_topic]["device_class"] == "motion"
    assert topics[motion_topic]["state_topic"] == "sentinel/1/motion"
    assert topics[motion_topic]["device"]["manufacturer"] == "Sentinel AI"

    # Check occupancy count sensor
    occupancy_topic = "homeassistant/sensor/sentinel_1/occupancy/config"
    assert occupancy_topic in topics
    assert topics[occupancy_topic]["unit_of_measurement"] == "people"

    # Check camera entity with restream URL
    cam_topic = "homeassistant/camera/sentinel_1/camera/config"
    assert cam_topic in topics
    assert topics[cam_topic]["stream_source"] == "rtsp://192.168.1.100:8554/live/1"


def test_frigate_event_builder():
    event = FrigateEventBuilder.build_frigate_event(
        event_type="new",
        camera_name="front_gate",
        label="person",
        confidence=0.95,
        bbox=[150, 200, 350, 580],
        zones=["entryway", "driveway"],
    )

    assert event["type"] == "new"
    assert event["before"] is None
    assert event["after"]["camera"] == "front_gate"
    assert event["after"]["label"] == "person"
    assert event["after"]["top_score"] == 0.95
    assert "entryway" in event["after"]["zones"]


def test_ha_bridge_alert_event_formatting():
    manager = HomeAssistantBridgeManager()
    messages = manager.format_alert_event(
        camera_id=2,
        camera_name="Warehouse Dock",
        alert_type="person",
        severity="critical",
        topic_prefix="sentinel",
    )

    assert len(messages) >= 2
    topics = [t for t, _ in messages]
    assert "sentinel/2/motion" in topics
    assert "sentinel/2/person" in topics
    assert "sentinel/events" in topics
