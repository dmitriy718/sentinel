"""User-facing settings API — notification prefs, system config, account info.

Users can configure everything EXCEPT protected fields (license, location,
contact info, subscription tier, add-ons) which require contacting Horizon Services.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.models.tenant import Tenant
from sentinel.models.user import User

router = APIRouter(prefix="/api/settings", tags=["settings"])


# --- Notification Preferences ---

class NotificationChannelConfig(BaseModel):
    """Configuration for a single notification channel."""
    enabled: bool = False

    # Email (SMTP)
    to_email: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_password: str | None = None

    # Telegram
    bot_token: str | None = None
    chat_id: str | None = None

    # SMS / WhatsApp (Twilio)
    account_sid: str | None = None
    auth_token: str | None = None
    from_number: str | None = None
    to_number: str | None = None


class NotificationPrefsUpdate(BaseModel):
    """Full notification preferences payload."""
    email: NotificationChannelConfig | None = None
    telegram: NotificationChannelConfig | None = None
    sms: NotificationChannelConfig | None = None
    whatsapp: NotificationChannelConfig | None = None


class NotificationPrefsResponse(BaseModel):
    email: dict | None = None
    telegram: dict | None = None
    sms: dict | None = None
    whatsapp: dict | None = None


def _mask_secrets(prefs: dict | None) -> dict:
    """Return prefs with sensitive fields masked for display."""
    if not prefs:
        return {}
    masked = {}
    secret_keys = {"smtp_password", "bot_token", "auth_token", "account_sid"}
    for channel, config in prefs.items():
        if not isinstance(config, dict):
            continue
        channel_masked = {}
        for k, v in config.items():
            if k in secret_keys and v:
                channel_masked[k] = v[:4] + "****" + v[-4:] if len(str(v)) > 8 else "****"
            else:
                channel_masked[k] = v
        masked[channel] = channel_masked
    return masked


@router.get("/notifications", response_model=NotificationPrefsResponse)
async def get_notification_prefs(
    user: User = Depends(get_current_user),
):
    """Get current user's notification preferences (secrets masked)."""
    masked = _mask_secrets(user.notification_prefs)
    return NotificationPrefsResponse(**masked)


@router.put("/notifications")
async def update_notification_prefs(
    body: NotificationPrefsUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Update notification preferences. Merges with existing config.

    Send a channel with enabled=false to disable it.
    Only send fields you want to change — existing values are preserved.
    """
    require_write_access(user)

    current_prefs = user.notification_prefs or {}
    update_data = body.model_dump(exclude_none=True)

    for channel, config in update_data.items():
        if not isinstance(config, dict):
            continue
        existing_channel = current_prefs.get(channel, {})
        # Don't overwrite secrets with masked values
        secret_keys = {"smtp_password", "bot_token", "auth_token", "account_sid"}
        for key, value in config.items():
            if key in secret_keys and isinstance(value, str) and "****" in value:
                continue  # Skip masked values
            if value is not None:
                existing_channel[key] = value
        current_prefs[channel] = existing_channel

    user.notification_prefs = current_prefs
    await session.commit()

    return {"status": "updated", "channels": list(current_prefs.keys())}


@router.post("/notifications/test/{channel}")
async def test_notification_channel(
    channel: str,
    user: User = Depends(get_current_user),
):
    """Send a test notification through a specific channel."""
    require_write_access(user)

    prefs = user.notification_prefs or {}
    channel_config = prefs.get(channel)
    if not channel_config or not channel_config.get("enabled"):
        raise HTTPException(status_code=400, detail=f"Channel '{channel}' is not configured or enabled")

    from sentinel.notifications.tasks import send_notification
    test_message = (
        "🔔 Sentinel Test Notification\n"
        "This is a test message from your Sentinel AI system.\n"
        "If you received this, your notification channel is working correctly."
    )

    try:
        send_notification.delay(
            channel=channel,
            alert_message=test_message,
            channel_config=channel_config,
        )
        return {"status": "sent", "channel": channel}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to queue test: {str(e)}")


# --- System Configuration ---

class SystemConfigResponse(BaseModel):
    """System configuration visible to the user."""
    # Editable
    confidence_threshold: float
    retention_days: int
    clip_saving: bool
    detect_all: bool
    model_name: str
    precision: str
    input_size: int

    # Read-only (displayed but not editable via this API)
    subscription_tier: str
    storage_quota_gb: int
    tenant_name: str


class SystemConfigUpdate(BaseModel):
    """Fields the user can change through the dashboard."""
    confidence_threshold: float | None = None
    retention_days: int | None = None
    model_name: str | None = None
    precision: str | None = None
    input_size: int | None = None


@router.get("/system", response_model=SystemConfigResponse)
async def get_system_config(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get system configuration. Includes editable and read-only fields."""
    config = load_config()

    # Get tenant info
    result = await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))
    tenant = result.scalar_one_or_none()

    # Get toggle states from Redis
    clip_saving = True
    detect_all = True
    try:
        import redis as redis_lib
        r = redis_lib.Redis.from_url(config.redis.url)
        save_clips_val = r.get("sentinel:config:save_clips")
        detect_all_val = r.get("sentinel:config:detect_all")
        clip_saving = save_clips_val != b"0" if save_clips_val is not None else True
        detect_all = detect_all_val != b"0" if detect_all_val is not None else True
    except Exception:
        pass

    return SystemConfigResponse(
        confidence_threshold=config.inference.confidence_threshold,
        retention_days=config.storage.retention_days,
        clip_saving=clip_saving,
        detect_all=detect_all,
        model_name=config.inference.model_name,
        precision=config.inference.precision,
        input_size=config.inference.input_size,
        subscription_tier=tenant.subscription_tier if tenant else "basic",
        storage_quota_gb=tenant.storage_quota_gb if tenant else 100,
        tenant_name=tenant.name if tenant else "Unknown",
    )


@router.put("/system")
async def update_system_config(
    body: SystemConfigUpdate,
    user: User = Depends(get_current_user),
):
    """Update system configuration. Changes written to sentinel.yaml."""
    require_write_access(user)

    import yaml
    from pathlib import Path

    config_path = Path("/opt/sentinel/config/sentinel.yaml")
    if not config_path.exists():
        raise HTTPException(status_code=500, detail="Config file not found on device")

    with open(config_path) as f:
        config = yaml.safe_load(f) or {}

    changes: dict[str, Any] = {}

    if body.confidence_threshold is not None:
        config.setdefault("inference", {})["confidence_threshold"] = body.confidence_threshold
        changes["confidence_threshold"] = body.confidence_threshold

    if body.retention_days is not None:
        config.setdefault("storage", {})["retention_days"] = body.retention_days
        changes["retention_days"] = body.retention_days

    if body.model_name is not None:
        config.setdefault("inference", {})["model_name"] = body.model_name
        changes["model_name"] = body.model_name

    if body.precision is not None:
        config.setdefault("inference", {})["precision"] = body.precision
        changes["precision"] = body.precision

    if body.input_size is not None:
        config.setdefault("inference", {})["input_size"] = body.input_size
        changes["input_size"] = body.input_size

    if changes:
        with open(config_path, "w") as f:
            yaml.dump(config, f, default_flow_style=False)

    return {"status": "applied", "changes": changes, "restart_required": bool(changes)}


# --- Pipeline Toggles (convenience wrappers) ---

@router.post("/toggle/clip-saving")
async def toggle_clip_saving(
    enabled: bool,
    user: User = Depends(get_current_user),
):
    """Toggle clip saving on/off. Takes effect immediately."""
    require_write_access(user)
    import redis as redis_lib
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    r.set("sentinel:config:save_clips", "1" if enabled else "0")
    return {"clip_saving": enabled}


@router.post("/toggle/detect-all")
async def toggle_detect_all(
    enabled: bool,
    user: User = Depends(get_current_user),
):
    """Toggle detect-all mode. Takes effect immediately."""
    require_write_access(user)
    import redis as redis_lib
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    r.set("sentinel:config:detect_all", "1" if enabled else "0")
    return {"detect_all": enabled}


# --- Account Info (read-only protected fields) ---

class AccountInfoResponse(BaseModel):
    """Account information — read-only fields managed by Horizon Services."""
    tenant_name: str
    subscription_tier: str
    storage_quota_gb: int
    user_email: str
    user_role: str
    support_contact: str = "support@horizonservices.com"
    support_phone: str = "1-800-HORIZON"


@router.get("/account")
async def get_account_info(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get account information. These fields can only be changed by contacting Horizon Services."""
    result = await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))
    tenant = result.scalar_one_or_none()

    return AccountInfoResponse(
        tenant_name=tenant.name if tenant else "Unknown",
        subscription_tier=tenant.subscription_tier if tenant else "basic",
        storage_quota_gb=tenant.storage_quota_gb if tenant else 100,
        user_email=user.email,
        user_role=user.role,
    )
