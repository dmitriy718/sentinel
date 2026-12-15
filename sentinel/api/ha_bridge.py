"""Home Assistant & Frigate Bridge API Router."""

from __future__ import annotations

from typing import Any

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_write_access,
)
from sentinel.models.camera import Camera
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.user import User
from sentinel.services.ha_bridge import HomeAssistantDiscoveryBuilder, global_ha_bridge
from sentinel.utils.audit import log_audit
from sentinel.utils.security import decrypt_value, encrypt_value, get_device_key

router = APIRouter(prefix="/api/ha-bridge", tags=["ha-bridge"])


def resolve_mqtt_password(config: HABridgeConfig) -> str | None:
    """Decrypt ``mqtt_password_enc`` with legacy plaintext fallback."""
    raw = config.mqtt_password_enc
    if not raw:
        return None
    try:
        return decrypt_value(raw, get_device_key())
    except (InvalidToken, ValueError):
        if raw.startswith("gAAAA"):
            return None
        return raw


class UpdateHABridgeConfigRequest(BaseModel):
    mqtt_broker_host: str = Field("localhost", max_length=255)
    mqtt_broker_port: int = Field(1883, ge=1, le=65535)
    mqtt_username: str | None = Field(None, max_length=100)
    mqtt_password: str | None = Field(None, max_length=100)
    discovery_prefix: str = Field("homeassistant", max_length=64)
    topic_prefix: str = Field("sentinel", max_length=64)
    is_enabled: bool = True
    re_stream_base_url: str | None = Field(None, max_length=255)


class TestEventRequest(BaseModel):
    camera_id: int
    alert_type: str = "person"
    severity: str = "high"


@router.get("/config", summary="Get Home Assistant & Frigate bridge settings")
async def get_bridge_config(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve tenant's MQTT and bridge configuration (owner/admin only)."""
    require_owner_or_admin(current_user)
    config = await global_ha_bridge.get_or_create_config(db, current_user.tenant_id)
    data = config.to_dict()
    data["has_mqtt_password"] = resolve_mqtt_password(config) is not None
    return data


@router.put("/config", summary="Update bridge settings")
async def update_bridge_config(
    payload: UpdateHABridgeConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update MQTT connection settings and discovery prefixes (owner/admin only)."""
    require_owner_or_admin(current_user)
    config = await global_ha_bridge.get_or_create_config(db, current_user.tenant_id)

    config.mqtt_broker_host = payload.mqtt_broker_host
    config.mqtt_broker_port = payload.mqtt_broker_port
    config.mqtt_username = payload.mqtt_username
    config.discovery_prefix = payload.discovery_prefix
    config.topic_prefix = payload.topic_prefix
    config.is_enabled = payload.is_enabled
    config.re_stream_base_url = payload.re_stream_base_url

    if payload.mqtt_password:
        config.mqtt_password_enc = encrypt_value(payload.mqtt_password, get_device_key())

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="ha_bridge.update_config",
        resource_type="ha_bridge_config",
        resource_id=str(config.id),
        details={
            "mqtt_broker_host": payload.mqtt_broker_host,
            "mqtt_broker_port": payload.mqtt_broker_port,
            "is_enabled": payload.is_enabled,
        },
    )
    await db.commit()
    await db.refresh(config)
    data = config.to_dict()
    data["has_mqtt_password"] = resolve_mqtt_password(config) is not None
    return data


@router.get("/discovery", summary="Get all Home Assistant auto-discovery payloads")
async def get_all_discovery_payloads(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Get all Home Assistant auto-discovery entity definitions across tenant cameras."""
    topics = await global_ha_bridge.generate_all_discoveries(db, current_user.tenant_id)
    return {
        "total_topics": len(topics),
        "topics": topics,
    }


@router.get("/discovery/{camera_id}", summary="Get discovery payload for specific camera")
async def get_camera_discovery(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Get Home Assistant MQTT entities for a specific camera."""
    res = await db.execute(
        select(Camera).where(
            Camera.tenant_id == current_user.tenant_id,
            Camera.id == camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = res.scalar_one_or_none()
    if not camera:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    config = await global_ha_bridge.get_or_create_config(db, current_user.tenant_id)
    topics = HomeAssistantDiscoveryBuilder.build_camera_discovery(
        camera_id=camera.id,
        camera_name=camera.name,
        discovery_prefix=config.discovery_prefix,
        topic_prefix=config.topic_prefix,
        restream_url=config.re_stream_base_url,
    )
    return {
        "camera_id": camera.id,
        "camera_name": camera.name,
        "total_topics": len(topics),
        "topics": topics,
    }


@router.post("/test-event", summary="Test format and dispatch of MQTT event")
async def test_event(
    payload: TestEventRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate and verify Home Assistant and Frigate MQTT event packet."""
    require_write_access(current_user)
    res = await db.execute(
        select(Camera).where(
            Camera.tenant_id == current_user.tenant_id,
            Camera.id == payload.camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = res.scalar_one_or_none()
    if not camera:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    config = await global_ha_bridge.get_or_create_config(db, current_user.tenant_id)
    messages = global_ha_bridge.format_alert_event(
        camera_id=camera.id,
        camera_name=camera.name,
        alert_type=payload.alert_type,
        severity=payload.severity,
        topic_prefix=config.topic_prefix,
    )

    return {
        "camera_id": camera.id,
        "camera_name": camera.name,
        "dispatched_messages_count": len(messages),
        "messages": [{"topic": topic, "payload": msg} for topic, msg in messages],
    }
