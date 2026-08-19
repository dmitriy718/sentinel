"""Home Assistant & Frigate Bridge database models."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class HABridgeConfig(Base):
    """Configuration for Home Assistant & Frigate MQTT / RTSP bridge."""

    __tablename__ = "ha_bridge_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, unique=True, index=True
    )
    mqtt_broker_host: Mapped[str] = mapped_column(String(255), default="localhost", nullable=False)
    mqtt_broker_port: Mapped[int] = mapped_column(Integer, default=1883, nullable=False)
    mqtt_username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mqtt_password_enc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    discovery_prefix: Mapped[str] = mapped_column(String(64), default="homeassistant", nullable=False)
    topic_prefix: Mapped[str] = mapped_column(String(64), default="sentinel", nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    re_stream_base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "mqtt_broker_host": self.mqtt_broker_host,
            "mqtt_broker_port": self.mqtt_broker_port,
            "mqtt_username": self.mqtt_username,
            "discovery_prefix": self.discovery_prefix,
            "topic_prefix": self.topic_prefix,
            "is_enabled": self.is_enabled,
            "re_stream_base_url": self.re_stream_base_url,
        }
