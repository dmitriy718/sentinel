"""Home Assistant & Frigate Bridge Service."""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.camera import Camera
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.version import __version__

logger = logging.getLogger("sentinel.services.ha_bridge")

_MQTT_PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SAFE_RESTREAM_SCHEMES = frozenset({"http", "https", "rtsp", "rtsps"})


def _validate_mqtt_prefix(value: str, label: str) -> str:
    if not isinstance(value, str) or not _MQTT_PREFIX_RE.match(value):
        raise ValueError(f"Invalid MQTT {label}: must match ^[A-Za-z0-9_-]+$")
    return value


def _sanitize_restream_url(url: str | None) -> str | None:
    if not url:
        return None
    scheme = urlsplit(url.strip()).scheme.lower()
    if scheme not in _SAFE_RESTREAM_SCHEMES:
        return None
    return url.strip()


class HomeAssistantDiscoveryBuilder:
    """Generates Home Assistant MQTT auto-discovery configuration payloads."""

    @staticmethod
    def build_camera_discovery(
        camera_id: int,
        camera_name: str,
        discovery_prefix: str = "homeassistant",
        topic_prefix: str = "sentinel",
        restream_url: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Generate full set of Home Assistant MQTT discovery payloads for a camera."""
        discovery_prefix = _validate_mqtt_prefix(discovery_prefix, "discovery_prefix")
        topic_prefix = _validate_mqtt_prefix(topic_prefix, "topic_prefix")
        safe_restream_url = _sanitize_restream_url(restream_url)
        node_id = f"sentinel_{camera_id}"
        device_info = {
            "identifiers": [f"sentinel_camera_{camera_id}"],
            "name": f"Sentinel {camera_name}",
            "manufacturer": "Sentinel AI",
            "model": "Edge Vision Appliance",
            "sw_version": __version__,
        }

        topics: dict[str, dict[str, Any]] = {}

        # 1. Motion Binary Sensor
        motion_topic = f"{discovery_prefix}/binary_sensor/{node_id}/motion/config"
        topics[motion_topic] = {
            "name": f"{camera_name} Motion",
            "unique_id": f"{node_id}_motion",
            "device_class": "motion",
            "state_topic": f"{topic_prefix}/{camera_id}/motion",
            "payload_on": "ON",
            "payload_off": "OFF",
            "device": device_info,
        }

        # 2. Person Occupancy Binary Sensor
        person_topic = f"{discovery_prefix}/binary_sensor/{node_id}/person/config"
        topics[person_topic] = {
            "name": f"{camera_name} Person Detected",
            "unique_id": f"{node_id}_person",
            "device_class": "occupancy",
            "state_topic": f"{topic_prefix}/{camera_id}/person",
            "payload_on": "ON",
            "payload_off": "OFF",
            "device": device_info,
        }

        # 3. Occupancy Count Sensor
        occupancy_topic = f"{discovery_prefix}/sensor/{node_id}/occupancy/config"
        topics[occupancy_topic] = {
            "name": f"{camera_name} Occupancy Count",
            "unique_id": f"{node_id}_occupancy",
            "state_topic": f"{topic_prefix}/{camera_id}/occupancy",
            "unit_of_measurement": "people",
            "icon": "mdi:account-group",
            "device": device_info,
        }

        # 4. Latest License Plate Sensor
        alpr_topic = f"{discovery_prefix}/sensor/{node_id}/latest_plate/config"
        topics[alpr_topic] = {
            "name": f"{camera_name} Latest License Plate",
            "unique_id": f"{node_id}_latest_plate",
            "state_topic": f"{topic_prefix}/{camera_id}/latest_plate",
            "icon": "mdi:car",
            "device": device_info,
        }

        # 5. Camera Image / Restream Entity
        camera_topic = f"{discovery_prefix}/camera/{node_id}/camera/config"
        camera_payload: dict[str, Any] = {
            "name": camera_name,
            "unique_id": f"{node_id}_camera",
            "topic": f"{topic_prefix}/{camera_id}/latest_frame",
            "device": device_info,
        }
        if safe_restream_url:
            camera_payload["stream_source"] = safe_restream_url
            camera_payload["configuration_url"] = safe_restream_url

        topics[camera_topic] = camera_payload

        return topics


class FrigateEventBuilder:
    """Builds Frigate NVR interoperable event payloads."""

    @staticmethod
    def build_frigate_event(
        event_type: str,  # "new", "update", "end"
        camera_name: str,
        label: str,
        confidence: float,
        bbox: list[int],
        zones: list[str] | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        """Format an object detection or alert into Frigate JSON event schema."""
        now = time.time()
        eid = event_id or f"{int(now * 1000)}-{camera_name}"

        event_state = {
            "id": eid,
            "camera": camera_name,
            "frame_time": now,
            "snapshot_time": now,
            "label": label,
            "sub_label": None,
            "top_score": float(confidence),
            "false_positive": False,
            "box": bbox,  # [x_min, y_min, x_max, y_max]
            "zones": zones or [],
            "current_zones": zones or [],
            "entered_zones": zones or [],
            "has_clip": True,
            "has_snapshot": True,
        }

        return {
            "type": event_type,
            "before": event_state if event_type in ("update", "end") else None,
            "after": event_state,
        }


class HomeAssistantBridgeManager:
    """Coordinates Home Assistant and Frigate MQTT state publishing and configuration."""

    async def get_or_create_config(self, db: AsyncSession, tenant_id: int) -> HABridgeConfig:
        res = await db.execute(
            select(HABridgeConfig).where(HABridgeConfig.tenant_id == tenant_id)
        )
        config = res.scalar_one_or_none()
        if not config:
            config = HABridgeConfig(
                tenant_id=tenant_id,
                mqtt_broker_host="localhost",
                mqtt_broker_port=1883,
                discovery_prefix="homeassistant",
                topic_prefix="sentinel",
                is_enabled=True,
            )
            db.add(config)
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                res = await db.execute(
                    select(HABridgeConfig).where(HABridgeConfig.tenant_id == tenant_id)
                )
                config = res.scalar_one()
            else:
                await db.refresh(config)
        return config

    async def generate_all_discoveries(
        self, db: AsyncSession, tenant_id: int
    ) -> dict[str, dict[str, Any]]:
        config = await self.get_or_create_config(db, tenant_id)
        res = await db.execute(
            select(Camera).where(
                Camera.tenant_id == tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
        cameras = res.scalars().all()

        all_topics: dict[str, dict[str, Any]] = {}
        for cam in cameras:
            cam_topics = HomeAssistantDiscoveryBuilder.build_camera_discovery(
                camera_id=cam.id,
                camera_name=cam.name,
                discovery_prefix=config.discovery_prefix,
                topic_prefix=config.topic_prefix,
                restream_url=config.re_stream_base_url,
            )
            all_topics.update(cam_topics)

        return all_topics

    def format_alert_event(
        self,
        camera_id: int,
        camera_name: str,
        alert_type: str,
        severity: str,
        topic_prefix: str = "sentinel",
    ) -> list[tuple[str, str | dict[str, Any]]]:
        """Format alert state updates into MQTT topic/payload pairs."""
        topic_prefix = _validate_mqtt_prefix(topic_prefix, "topic_prefix")
        messages: list[tuple[str, str | dict[str, Any]]] = []

        # Motion / State Topic
        messages.append((f"{topic_prefix}/{camera_id}/motion", "ON"))

        if alert_type == "person":
            messages.append((f"{topic_prefix}/{camera_id}/person", "ON"))

        # Frigate-compatible event payload
        frigate_payload = FrigateEventBuilder.build_frigate_event(
            event_type="new",
            camera_name=camera_name,
            label=alert_type,
            confidence=0.92,
            bbox=[100, 100, 400, 600],
        )
        messages.append((f"{topic_prefix}/events", frigate_payload))

        return messages


# Global Bridge Singleton
global_ha_bridge = HomeAssistantBridgeManager()
