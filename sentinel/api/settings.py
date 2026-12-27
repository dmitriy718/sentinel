"""User-facing settings API — notification prefs, system config, account info.

Users can configure everything EXCEPT protected fields (license, location,
contact info, subscription tier, add-ons) which require contacting Horizon Services.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from sentinel.api.deps import (
    get_authenticated_user,
    get_current_user,
    get_db_session,
    require_platform_admin,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.footage.changes import (
    change_request_response,
    create_change_request,
    serialize_change_request,
)
from sentinel.footage.inline import respond_after_approval
from sentinel.footage.policy import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS
from sentinel.inference.recommendation import SUPPORTED_DETECTORS
from sentinel.middleware.rate_limit import auth_limiter, enforce_rate_limit
from sentinel.models.auth_session import AuthSession
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.notifications.preferences import (
    SECRET_KEYS,
    decrypt_preferences,
    encrypt_preferences,
)
from sentinel.services.session_revocation import publish_revocations_async
from sentinel.utils.audit import log_audit
from sentinel.utils.config_file import update_config_file
from sentinel.utils.runtime_flags import get_runtime_flags, set_runtime_flag
from sentinel.utils.passwords import (
    MAX_PASSWORD_BYTES,
    MIN_PASSWORD_CHARACTERS,
    password_policy_message,
    validate_password_policy,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


# --- Notification Preferences ---

class NotificationChannelConfig(BaseModel):
    """Configuration for a single notification channel."""
    enabled: bool = False
    hourly_budget: int | None = Field(default=None, ge=1, le=1000)

    # Email (SMTP)
    to_email: str | None = Field(default=None, max_length=254)
    smtp_host: str | None = Field(default=None, max_length=253)
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_user: str | None = Field(default=None, max_length=254)
    smtp_password: str | None = Field(default=None, max_length=1024)

    # Telegram
    bot_token: str | None = Field(default=None, max_length=512)
    chat_id: str | None = Field(default=None, max_length=128)

    # SMS / WhatsApp (Twilio)
    account_sid: str | None = Field(default=None, max_length=128)
    auth_token: str | None = Field(default=None, max_length=512)
    from_number: str | None = Field(default=None, max_length=32)
    to_number: str | None = Field(default=None, max_length=32)

    # Slack (Incoming Webhook)
    webhook_url: str | None = Field(default=None, max_length=1000)


class NotificationPrefsUpdate(BaseModel):
    """Full notification preferences payload."""
    email: NotificationChannelConfig | None = None
    telegram: NotificationChannelConfig | None = None
    sms: NotificationChannelConfig | None = None
    whatsapp: NotificationChannelConfig | None = None
    slack: NotificationChannelConfig | None = None


class NotificationPrefsResponse(BaseModel):
    email: dict | None = None
    telegram: dict | None = None
    sms: dict | None = None
    whatsapp: dict | None = None
    slack: dict | None = None


_SECRET_KEYS = SECRET_KEYS


def _encrypt_secrets(prefs: dict) -> dict:
    """Encrypt secret fields before storing in the database."""
    return encrypt_preferences(prefs)


def _decrypt_secrets(prefs: dict) -> dict:
    """Decrypt secret fields when reading from the database."""
    return decrypt_preferences(prefs)


def _masked_secret_sentinel(value: str) -> str:
    return value[:4] + "****" + value[-4:] if len(value) > 8 else "****"


def _mask_secrets(prefs: dict | None) -> dict:
    """Return prefs with sensitive fields masked for display."""
    if not prefs:
        return {}
    # Decrypt first, then mask for display
    decrypted = _decrypt_secrets(prefs) if prefs else {}
    masked = {}
    for channel, config in decrypted.items():
        if not isinstance(config, dict):
            continue
        channel_masked = {}
        for k, v in config.items():
            if k in _SECRET_KEYS and v:
                channel_masked[k] = _masked_secret_sentinel(str(v))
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

    current_prefs = _decrypt_secrets(user.notification_prefs or {})
    update_data = body.model_dump(exclude_none=True)

    for channel, config in update_data.items():
        if not isinstance(config, dict):
            continue
        existing_channel = current_prefs.get(channel, {})
        for key, value in config.items():
            if key in _SECRET_KEYS and isinstance(value, str):
                existing_secret = existing_channel.get(key)
                if existing_secret and value == _masked_secret_sentinel(str(existing_secret)):
                    continue  # Skip exact masked sentinel — keep existing secret
                if not existing_secret and value == "****":
                    continue
            if value is not None:
                existing_channel[key] = value
        current_prefs[channel] = existing_channel

    # Encrypt secrets before writing to DB (copy dict + flag_modified so ORM persists JSON)
    user.notification_prefs = dict(_encrypt_secrets(current_prefs))
    flag_modified(user, "notification_prefs")
    await log_audit(
        session, user.tenant_id, user.id,
        action="settings.notifications_update", resource_type="settings",
        details={"channels_modified": list(update_data.keys())},
    )
    await session.commit()

    _send_audit_notification(user.email, "Notification channels updated",
                             f"Channels modified: {', '.join(update_data.keys())}")
    return {"status": "updated", "channels": list(current_prefs.keys())}


@router.post("/notifications/test/{channel}")
async def test_notification_channel(
    channel: str,
    request: Request,
    user: User = Depends(get_current_user),
):
    """Send a test notification through a specific channel."""
    require_write_access(user)
    await enforce_rate_limit(
        request,
        identity=f"tenant:{user.tenant_id}:user:{user.id}",
        group_override="settings:notifications_test",
        limit_override=(10, 60),
    )

    prefs = _decrypt_secrets(user.notification_prefs or {})
    channel_config = prefs.get(channel)
    if not channel_config or not channel_config.get("enabled"):
        raise HTTPException(status_code=400, detail=f"Channel '{channel}' is not configured or enabled")

    from sentinel.notifications.tasks import dispatch_with_tracking
    test_message = (
        "\U0001f514 Sentinel Test Notification\n"
        "This is a test message from your Sentinel AI system.\n"
        "If you received this, your notification channel is working correctly."
    )

    try:
        result = await dispatch_with_tracking(
            channel=channel,
            message=test_message,
            channel_config=channel_config,
            max_retries=1,
            base_delay=1.0,
        )
        return {"status": result["delivery_status"], "channel": channel}
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="The notification provider test could not be completed",
        )


@router.post("/notifications/test")
async def test_all_notification_channels(
    request: Request,
    user: User = Depends(get_current_user),
):
    """Send a test notification through ALL configured and enabled channels.

    This allows users to verify their entire notification setup works in one
    request. Returns per-channel results showing which channels were tested
    and their delivery status.
    """
    require_write_access(user)
    await enforce_rate_limit(
        request,
        identity=f"tenant:{user.tenant_id}:user:{user.id}",
        group_override="settings:notifications_test",
        limit_override=(10, 60),
    )

    prefs = _decrypt_secrets(user.notification_prefs or {})
    _KNOWN_CHANNELS = {"email", "telegram", "sms", "whatsapp", "slack"}

    enabled_channels: dict[str, dict] = {}
    for channel_name in _KNOWN_CHANNELS:
        channel_config = prefs.get(channel_name)
        if isinstance(channel_config, dict) and channel_config.get("enabled"):
            enabled_channels[channel_name] = channel_config

    if not enabled_channels:
        raise HTTPException(
            status_code=400,
            detail="No notification channels are configured and enabled",
        )

    from sentinel.notifications.tasks import dispatch_with_tracking

    test_message = (
        "\U0001f514 Sentinel Test Notification\n"
        "This is a test message from your Sentinel AI system.\n"
        "If you received this, your notification channel is working correctly."
    )

    results: list[dict] = []
    for channel_name, channel_config in enabled_channels.items():
        result = await dispatch_with_tracking(
            channel=channel_name,
            message=test_message,
            channel_config=channel_config,
            max_retries=1,  # Only 1 retry for test notifications to keep it fast
            base_delay=1.0,
        )
        results.append(
            {
                "channel": result.get("channel", channel_name),
                "delivery_status": result.get("delivery_status", "failed"),
                "retry_count": int(result.get("retry_count") or 0),
            }
        )

    return {
        "status": "completed",
        "channels_tested": len(results),
        "results": results,
    }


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
    resource_mode: str

    # Read-only (displayed but not editable via this API)
    subscription_tier: str
    storage_quota_gb: int
    tenant_name: str
    can_manage_appliance: bool
    timezone: str


_VALID_MODELS = SUPPORTED_DETECTORS
_VALID_PRECISIONS = {"fp16", "fp32", "int8"}
_VALID_INPUT_SIZES = {320, 480, 640}
_VALID_RESOURCE_MODES = {"efficiency", "balanced", "detail"}


class SystemConfigUpdate(BaseModel):
    """Fields the user can change through the dashboard."""
    confidence_threshold: float | None = None
    retention_days: int | None = None
    model_name: str | None = None
    precision: str | None = None
    input_size: int | None = None
    resource_mode: str | None = None
    timezone: str | None = None

    from pydantic import model_validator

    @model_validator(mode="after")
    def validate_values(self):
        if self.model_name is not None and self.model_name not in _VALID_MODELS:
            raise ValueError(f"model_name must be one of: {', '.join(sorted(_VALID_MODELS))}")
        if self.precision is not None and self.precision not in _VALID_PRECISIONS:
            raise ValueError(f"precision must be one of: {', '.join(sorted(_VALID_PRECISIONS))}")
        if self.input_size is not None and self.input_size not in _VALID_INPUT_SIZES:
            raise ValueError(f"input_size must be one of: {', '.join(str(s) for s in sorted(_VALID_INPUT_SIZES))}")
        if (
            self.resource_mode is not None
            and self.resource_mode not in _VALID_RESOURCE_MODES
        ):
            raise ValueError(
                "resource_mode must be efficiency, balanced, or detail"
            )
        if self.confidence_threshold is not None and not (0.05 <= self.confidence_threshold <= 0.99):
            raise ValueError("confidence_threshold must be between 0.05 and 0.99")
        if self.retention_days is not None and not (
            RETENTION_MIN_DAYS <= self.retention_days <= RETENTION_MAX_DAYS
        ):
            raise ValueError(
                f"retention_days must be between {RETENTION_MIN_DAYS} and {RETENTION_MAX_DAYS}"
            )
        if self.timezone is not None:
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("timezone must be a valid IANA timezone") from exc
        return self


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

    flags = {"save_clips": True, "detect_all": True}
    try:
        flags = await get_runtime_flags(config, user.tenant_id)
    except Exception:
        pass

    return SystemConfigResponse(
        confidence_threshold=config.inference.confidence_threshold,
        retention_days=tenant.retention_days if tenant else config.storage.retention_days,
        clip_saving=flags["save_clips"],
        detect_all=flags["detect_all"],
        model_name=config.inference.model_name,
        precision=config.inference.precision,
        input_size=config.inference.input_size,
        resource_mode=config.inference.resource_mode,
        subscription_tier=tenant.subscription_tier if tenant else "basic",
        storage_quota_gb=tenant.storage_quota_gb if tenant else 100,
        tenant_name=tenant.name if tenant else "Unknown",
        can_manage_appliance=user.is_platform_admin,
        timezone=tenant.timezone if tenant else "UTC",
    )


@router.put("/system")
async def update_system_config(
    body: SystemConfigUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Update tenant retention and, for platform admins, appliance inference."""
    require_write_access(user)
    current = load_config()
    changes: dict[str, Any] = {}
    audit_details: dict[str, Any] = {}
    pending_change = None
    if body.retention_days is not None:
        tenant_result = await session.execute(
            select(Tenant).where(Tenant.id == user.tenant_id)
        )
        tenant = tenant_result.scalar_one_or_none()
        if tenant is None:
            raise HTTPException(status_code=404, detail="Tenant not found")
        if body.retention_days < tenant.retention_days:
            # Shortening retention deletes footage sooner: owner dual control
            # and a delay before it takes effect.
            pending_change = await create_change_request(
                session,
                user,
                "retention.decrease",
                {"retention_days": body.retention_days},
            )
        elif body.retention_days > tenant.retention_days:
            audit_details["retention_days"] = {
                "from": tenant.retention_days,
                "to": body.retention_days,
            }
            tenant.retention_days = body.retention_days
            changes["retention_days"] = body.retention_days
    if body.timezone is not None:
        tenant_result = await session.execute(
            select(Tenant).where(Tenant.id == user.tenant_id)
        )
        tenant = tenant_result.scalar_one_or_none()
        if tenant is None:
            raise HTTPException(status_code=404, detail="Tenant not found")
        tenant.timezone = body.timezone
        changes["timezone"] = body.timezone

    inference_changes = {
        key: value
        for key, value in {
            "confidence_threshold": body.confidence_threshold,
            "model_name": body.model_name,
            "precision": body.precision,
            "input_size": body.input_size,
            "resource_mode": body.resource_mode,
        }.items()
        if value is not None
    }
    if inference_changes and (
        body.retention_days is not None or body.timezone is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="Save tenant retention and appliance inference in separate requests",
        )
    if inference_changes:
        require_platform_admin(user)
        from sentinel.inference.engine import ModelManager

        model_name = str(
            inference_changes.get("model_name", current.inference.model_name)
        )
        precision = str(
            inference_changes.get("precision", current.inference.precision)
        )
        try:
            await asyncio.to_thread(
                ModelManager(current.storage.models_dir).resolve_runtime_model,
                model_name,
                precision,
            )
            await asyncio.to_thread(
                update_config_file,
                {"inference": inference_changes},
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        changes.update(inference_changes)
        if body.resource_mode is not None:
            try:
                import redis.asyncio as redis_async

                client = redis_async.from_url(current.redis.url)
                try:
                    await client.set(
                        "sentinel:control:resource_mode",
                        body.resource_mode,
                    )
                finally:
                    await client.aclose()
            except Exception:
                # The file is authoritative and will apply on process restart.
                pass

    if changes:
        await log_audit(
            session,
            user.tenant_id,
            user.id,
            action="settings.system_update",
            resource_type="settings",
            details={"fields": sorted(changes), **audit_details},
        )
    if changes or pending_change is not None:
        await session.commit()
    if changes:
        _send_audit_notification(user.email, "System config updated",
                                 f"Changed: {', '.join(f'{k}={v}' for k, v in changes.items())}")
    status_label = "applied"
    if pending_change is not None:
        status_label = (
            "pending_approval" if pending_change.status == "pending" else "scheduled"
        )
    response: dict[str, Any] = {
        "status": status_label,
        "changes": changes,
        "restart_required": bool(inference_changes),
    }
    if pending_change is not None:
        response["pending_change"] = await serialize_change_request(
            session, pending_change
        )
    return response


# --- Pipeline Toggles (convenience wrappers) ---

@router.post("/toggle/clip-saving")
async def toggle_clip_saving(
    enabled: bool,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Enable clip saving immediately; disabling needs owner dual control.

    Turning recording off stops evidence from being captured, so it is a
    footage change: it records a change request that Sentinel's worker
    applies after the required owner approvals.
    """
    if not enabled:
        request = await create_change_request(
            session, user, "recording.disable_clip_saving"
        )
        await session.commit()
        return await change_request_response(session, request)
    require_write_access(user)
    config = load_config()
    await set_runtime_flag(config, user.tenant_id, "save_clips", True)
    await log_audit(
        session, user.tenant_id, user.id,
        action="settings.clip_saving_enabled", resource_type="settings",
    )
    await session.commit()
    _send_audit_notification(user.email, "Clip saving toggled", "Clip saving enabled")
    return {"clip_saving": True}


@router.post("/toggle/detect-all")
async def toggle_detect_all(
    enabled: bool,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Enable detect-all immediately; turning it off needs owner approval."""
    if not enabled:
        request = await create_change_request(session, user, "detect_all.disable")
        await session.commit()
        return await respond_after_approval(session, request)
    require_write_access(user)
    config = load_config()
    await set_runtime_flag(config, user.tenant_id, "detect_all", enabled)
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="settings.detect_all_enabled",
        resource_type="settings",
    )
    await session.commit()
    _send_audit_notification(user.email, "Detect-all toggled",
                             f"Detect-all mode {'enabled' if enabled else 'disabled'}")
    return {"detect_all": enabled}


# --- Account Info (read-only protected fields) ---

class AccountInfoResponse(BaseModel):
    """Account information — read-only fields managed by Horizon Services."""
    tenant_name: str
    subscription_tier: str
    storage_quota_gb: int
    user_email: str
    user_role: str
    support_contact: str = "support@horizonsvc.com"
    support_phone: str = "1-866-218-1218"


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


# --- Password Change ---

class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=1, max_length=72)


class PasswordValidation(BaseModel):
    """Password validation result with per-rule status."""
    valid: bool
    min_length: bool
    within_max_bytes: bool
    has_uppercase: bool
    has_lowercase: bool
    has_number: bool
    has_symbol: bool
    has_no_whitespace: bool
    min_characters: int = MIN_PASSWORD_CHARACTERS
    max_utf8_bytes: int = MAX_PASSWORD_BYTES


def validate_password(password: str) -> PasswordValidation:
    """Validate password against all rules."""
    return PasswordValidation(**validate_password_policy(password).as_dict())


class PasswordValidateRequest(BaseModel):
    password: str = Field(max_length=256)


@router.post("/password/validate", response_model=PasswordValidation)
async def validate_password_endpoint(
    body: PasswordValidateRequest,
    user: User = Depends(get_authenticated_user),
):
    """Live password validation — returns which rules pass/fail."""
    return validate_password(body.password)


@router.post("/password/change")
async def change_password(
    body: PasswordChangeRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_authenticated_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Change password with full validation and auth rate limiting."""
    await auth_limiter(request, identity=user.email)
    from sentinel.utils.security import verify_password, hash_password

    # Verify current password
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if verify_password(body.new_password, user.password_hash):
        raise HTTPException(
            status_code=400,
            detail="New password must be different from the current password",
        )

    # Validate new password
    validation = validate_password(body.new_password)
    if not validation.valid:
        raise HTTPException(
            status_code=400,
            detail=password_policy_message(
                validate_password_policy(body.new_password)
            ),
        )

    # Update password
    user.password_hash = hash_password(body.new_password)
    user.password_change_required = False
    user.token_version += 1
    await session.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await log_audit(
        session, user.tenant_id, user.id,
        action="password.change", resource_type="user",
        resource_id=str(user.id),
        details={"email": user.email},
    )
    await session.commit()
    await publish_revocations_async([user.id])
    response.delete_cookie("sentinel_access", path="/api")
    response.delete_cookie("sentinel_refresh", path="/api/auth")

    # Audit: notify about password change
    _send_audit_notification(user.email, "Password changed", "User changed their account password")

    return {"status": "password_changed"}


# --- Audit Trail Notifications ---

def _send_audit_notification(user_email: str, action: str, details: str) -> None:
    """Record settings changes locally; outbound audit requires user opt-in."""
    import logging

    logging.getLogger("sentinel.audit").info(
        "Settings audit: user=%s action=%s details=%s",
        user_email,
        action,
        details,
    )


# --- Notification Preferences (granular toggle per notification type) ---

class NotificationTypePrefs(BaseModel):
    """Granular notification preferences — which types of notifications to receive."""
    # Security Alerts
    alert_critical: bool = True
    alert_high: bool = True
    alert_medium: bool = True
    alert_low: bool = False
    alert_info: bool = False

    # System Events
    camera_online: bool = True
    camera_offline: bool = True
    system_error: bool = True
    system_warning: bool = False
    disk_space_low: bool = True
    gpu_temp_high: bool = True

    # Account Events
    password_changed: bool = True
    settings_changed: bool = True
    login_from_new_ip: bool = True


@router.get("/notification-types", response_model=NotificationTypePrefs)
async def get_notification_type_prefs(
    user: User = Depends(get_current_user),
):
    """Get granular notification type preferences."""
    prefs = user.notification_prefs or {}
    type_prefs = prefs.get("alert_types") or prefs.get("_type_preferences") or {}
    return NotificationTypePrefs(**type_prefs) if type_prefs else NotificationTypePrefs()


@router.put("/notification-types")
async def update_notification_type_prefs(
    body: NotificationTypePrefs,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Update which notification types are enabled/disabled."""
    require_write_access(user)

    dumped = body.model_dump()
    prefs = dict(user.notification_prefs or {})
    prefs["alert_types"] = dumped
    prefs["_type_preferences"] = dumped
    user.notification_prefs = prefs
    flag_modified(user, "notification_prefs")
    await log_audit(
        session, user.tenant_id, user.id,
        action="settings.notification_types_update", resource_type="settings",
        details={"preferences": dumped},
    )
    await session.commit()

    _send_audit_notification(user.email, "Notification preferences updated",
                             "User modified notification type preferences")

    return {"status": "updated"}
