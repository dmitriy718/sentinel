"""Admin-only API endpoints — fleet management, config push, user management, audit."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_platform_admin
from sentinel.footage.policy import active_owner_ids
from sentinel.models.alert import Alert
from sentinel.models.audit import AuditLog
from sentinel.models.camera import Camera
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.auth_session import AuthSession
from sentinel.services import session_revocation
from sentinel.utils.audit import log_audit
from sentinel.utils.config_file import update_config_file
from sentinel.utils.runtime_flags import get_runtime_flags, set_runtime_flag
from sentinel.utils.security import hash_password
from sentinel.utils.passwords import (
    password_policy_message,
    validate_password_policy,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])


async def notify_user_sessions_changed(user_id: int) -> None:
    """Immediately broadcast session revocation for ``user_id`` across live relays."""
    await session_revocation.publish_revocations_async([user_id])


def require_admin(user: User) -> User:
    """Backward-compatible alias for the platform authorization gate."""
    return require_platform_admin(user)


class TenantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=63)
    subscription_tier: str = "basic"
    storage_quota_gb: int = Field(default=100, ge=1, le=1_000_000)


class TenantResponse(BaseModel):
    id: int
    name: str
    slug: str
    subscription_tier: str
    storage_quota_gb: int
    retention_days: int

    model_config = ConfigDict(from_attributes=True)


class TenantSummary(BaseModel):
    id: int
    name: str
    slug: str
    subscription_tier: str
    camera_count: int
    alert_count_7d: int


VALID_ROLES = {"admin", "owner", "viewer"}


class UserCreate(BaseModel):
    tenant_id: int | None = None
    email: str
    password: str
    role: str = "viewer"

    @model_validator(mode="after")
    def validate_role(self):
        if self.role not in VALID_ROLES:
            raise ValueError(f"role must be one of: {', '.join(sorted(VALID_ROLES))}")
        return self

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if (
            len(normalized) > 254
            or normalized.count("@") != 1
            or not all(normalized.split("@"))
        ):
            raise ValueError("Enter a valid email address")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        result = validate_password_policy(value)
        if not result.valid:
            raise ValueError(password_policy_message(result))
        return value


class UserUpdate(BaseModel):
    role: str | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def validate_role(self):
        if self.role is not None and self.role not in {"admin", "viewer"}:
            raise ValueError("role can only be updated to admin or viewer; use owner quorum for owner changes")
        return self


class UserResponse(BaseModel):
    id: int
    email: str
    role: str
    tenant_id: int
    is_active: bool
    is_platform_admin: bool
    password_change_required: bool

    model_config = ConfigDict(from_attributes=True)


# --- Tenant Management ---

@router.post("/tenants", response_model=TenantResponse, status_code=201)
async def create_tenant(
    body: TenantCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)
    tenant = Tenant(
        name=body.name,
        slug=body.slug,
        subscription_tier=body.subscription_tier,
        storage_quota_gb=body.storage_quota_gb,
    )
    session.add(tenant)
    await session.commit()
    await session.refresh(tenant)
    return tenant


@router.get("/tenants", response_model=list[TenantSummary])
async def list_tenants(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)
    from datetime import timedelta

    cutoff_7d = datetime.now(timezone.utc) - timedelta(days=7)
    camera_counts = (
        select(Camera.tenant_id, func.count(Camera.id).label("camera_count"))
        .where(Camera.deleted_at.is_(None))
        .group_by(Camera.tenant_id)
        .subquery()
    )
    alert_counts = (
        select(Alert.tenant_id, func.count(Alert.id).label("alert_count"))
        .where(Alert.created_at >= cutoff_7d)
        .group_by(Alert.tenant_id)
        .subquery()
    )
    result = await session.execute(
        select(
            Tenant,
            func.coalesce(camera_counts.c.camera_count, 0),
            func.coalesce(alert_counts.c.alert_count, 0),
        )
        .outerjoin(camera_counts, camera_counts.c.tenant_id == Tenant.id)
        .outerjoin(alert_counts, alert_counts.c.tenant_id == Tenant.id)
        .order_by(Tenant.id)
        .limit(limit)
        .offset(offset)
    )
    return [
        TenantSummary(
            id=tenant.id,
            name=tenant.name,
            slug=tenant.slug,
            subscription_tier=tenant.subscription_tier,
            camera_count=int(camera_count),
            alert_count_7d=int(alert_count),
        )
        for tenant, camera_count, alert_count in result
    ]


# --- User Management ---

def _require_platform_or_tenant_owner(user: User) -> User:
    if not user.is_active or (not user.is_platform_admin and user.role != "owner"):
        raise HTTPException(
            status_code=403,
            detail="Platform administrator or tenant owner access required",
        )
    return user


@router.post("/users", response_model=UserResponse, status_code=201)
async def create_user(
    body: UserCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _require_platform_or_tenant_owner(user)
    target_tenant_id = body.tenant_id if body.tenant_id is not None else user.tenant_id
    if not user.is_platform_admin:
        if target_tenant_id != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cannot manage users in another tenant")
        if body.role == "owner":
            raise HTTPException(
                status_code=403,
                detail="Additional owners require footage owner promotion approval",
            )

    # Verify tenant exists
    result = await session.execute(select(Tenant).where(Tenant.id == target_tenant_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Owners control footage under dual control. A platform administrator may
    # bootstrap a tenant's first owner but cannot add owners afterwards, which
    # would let the platform add its own approvers.
    if body.role == "owner" and await active_owner_ids(session, target_tenant_id):
        raise HTTPException(
            status_code=403,
            detail="This tenant already has an owner; platform administrators cannot add more owners",
        )

    new_user = User(
        tenant_id=target_tenant_id,
        email=body.email,
        password_hash=hash_password(body.password),
        role=body.role,
        password_change_required=True,
    )
    session.add(new_user)
    await session.flush()
    await log_audit(
        session, target_tenant_id, user.id,
        action="user.create", resource_type="user",
        resource_id=str(new_user.id),
        details={"email": body.email, "role": body.role, "tenant_id": target_tenant_id},
    )
    await session.commit()
    await session.refresh(new_user)
    return new_user


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    tenant_id: int | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _require_platform_or_tenant_owner(user)
    query = select(User)
    if user.is_platform_admin:
        if tenant_id is not None:
            query = query.where(User.tenant_id == tenant_id)
    else:
        if tenant_id is not None and tenant_id != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cannot list users of another tenant")
        query = query.where(User.tenant_id == user.tenant_id, User.is_platform_admin.is_(False))
    query = query.limit(limit).offset(offset)
    result = await session.execute(query)
    return result.scalars().all()


@router.patch("/users/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: int,
    body: UserUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _require_platform_or_tenant_owner(user)
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="Cannot modify your own account role or status here")

    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.is_platform_admin:
        if target.tenant_id != user.tenant_id or target.is_platform_admin:
            raise HTTPException(status_code=403, detail="Cannot modify this user")
        if target.role == "owner":
            raise HTTPException(
                status_code=403,
                detail="Changing an owner's role or status requires the footage owner quorum workflow",
            )
    else:
        if target.is_platform_admin and body.is_active is False:
            remaining_result = await session.execute(
                select(func.count(User.id)).where(
                    User.is_platform_admin.is_(True),
                    User.is_active.is_(True),
                    User.id != target.id,
                )
            )
            if (remaining_result.scalar() or 0) < 1:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot deactivate the last active platform administrator",
                )
        if target.role == "owner" and body.is_active is False and target.is_active:
            remaining_owners = await active_owner_ids(session, target.tenant_id)
            remaining_owners.discard(target.id)
            if len(remaining_owners) <= 1:
                raise HTTPException(
                    status_code=403,
                    detail="Platform administrators cannot deactivate this owner",
                )

    changed = False
    if body.role is not None and body.role != target.role:
        if target.role == "owner":
            raise HTTPException(
                status_code=403,
                detail="Removing an owner requires the footage owner quorum workflow",
            )
        target.role = body.role
        changed = True
    if body.is_active is not None and body.is_active != target.is_active:
        target.is_active = body.is_active
        changed = True

    if changed:
        target.token_version += 1
        await session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == target.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await log_audit(
            session, target.tenant_id, user.id,
            action="user.update", resource_type="user",
            resource_id=str(target.id),
            details={"role": target.role, "is_active": target.is_active},
        )
        await session.commit()
        await session.refresh(target)
        await notify_user_sessions_changed(target.id)
    return target


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _require_platform_or_tenant_owner(user)
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")

    result = await session.execute(select(User).where(User.id == user_id))
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.is_platform_admin:
        if target.tenant_id != user.tenant_id or target.is_platform_admin:
            raise HTTPException(status_code=403, detail="Cannot delete this user")
        if target.role == "owner":
            raise HTTPException(
                status_code=403,
                detail="Removing an owner requires the footage owner quorum workflow",
            )

    if target.is_platform_admin:
        remaining_result = await session.execute(
            select(func.count(User.id)).where(
                User.is_platform_admin.is_(True),
                User.is_active.is_(True),
                User.id != target.id,
            )
        )
        if (remaining_result.scalar() or 0) < 1:
            raise HTTPException(
                status_code=409,
                detail="Cannot deactivate the last active platform administrator",
            )

    if target.role == "owner" and target.is_active:
        remaining_owners = await active_owner_ids(session, target.tenant_id)
        remaining_owners.discard(target.id)
        if len(remaining_owners) <= 1:
            # Going from two owners to one would let a single owner change
            # footage alone. Removing an owner is the tenant owners' decision.
            raise HTTPException(
                status_code=403,
                detail=(
                    "Platform administrators cannot deactivate this owner: it would remove "
                    "two-owner approval or leave the tenant without an owner"
                ),
            )

    target.is_active = False
    target.token_version += 1
    await session.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == target.id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await log_audit(
        session, user.tenant_id, user.id,
        action="user.deactivate", resource_type="user",
        resource_id=str(user_id),
        details={"email": target.email, "role": target.role},
    )
    await session.commit()
    await notify_user_sessions_changed(target.id)


# --- Config Push ---

class ConfigPush(BaseModel):
    """Configuration update to apply to this device."""
    confidence_threshold: float | None = Field(default=None, ge=0.05, le=0.99)
    retention_days: int | None = Field(default=None, ge=7, le=365)


@router.post("/config/push")
async def push_config(
    body: ConfigPush,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Push configuration updates to this device (admin only).

    Updates are applied to the system config and take effect
    on next service restart or config reload.
    """
    require_admin(user)

    changes = {}
    sections: dict[str, dict[str, object]] = {}
    if body.confidence_threshold is not None:
        sections.setdefault("inference", {})["confidence_threshold"] = (
            body.confidence_threshold
        )
        changes["confidence_threshold"] = body.confidence_threshold

    if body.retention_days is not None:
        sections.setdefault("storage", {})["retention_days"] = body.retention_days
        changes["retention_days"] = body.retention_days

    try:
        if sections:
            await asyncio.to_thread(update_config_file, sections)
    except (FileNotFoundError, ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"status": "applied", "changes": changes}


# --- Pipeline Toggles ---

@router.post("/toggle/save-clips")
async def toggle_save_clips(
    enabled: bool,
    tenant_id: int | None = None,
    user: User = Depends(get_current_user),
):
    """Re-enable clip saving for a tenant.

    Platform administrators cannot stop a tenant's recording: disabling clip
    saving is a footage change reserved for that tenant's owners under dual
    control (``POST /api/settings/toggle/clip-saving``).
    """
    require_admin(user)
    if not enabled:
        raise HTTPException(
            status_code=403,
            detail="Only the tenant's owners can disable clip saving",
        )
    from sentinel.config import load_config

    config = load_config()
    target_tenant = tenant_id or user.tenant_id
    await set_runtime_flag(config, target_tenant, "save_clips", enabled)
    return {"tenant_id": target_tenant, "save_clips": enabled}


@router.post("/toggle/detect-all")
async def toggle_detect_all(
    enabled: bool,
    tenant_id: int | None = None,
    user: User = Depends(get_current_user),
):
    """Turn detect-all on for a tenant. Platform administrators cannot turn it
    off: reducing what a tenant records is that tenant's owners' decision."""
    require_admin(user)
    if not enabled:
        raise HTTPException(
            status_code=403,
            detail="Only the tenant's owners can turn off detect-all",
        )
    from sentinel.config import load_config

    config = load_config()
    target_tenant = tenant_id or user.tenant_id
    await set_runtime_flag(config, target_tenant, "detect_all", enabled)
    return {"tenant_id": target_tenant, "detect_all": enabled}


@router.get("/toggles")
async def get_toggles(
    tenant_id: int | None = None,
    user: User = Depends(get_current_user),
):
    """Get current pipeline toggle states."""
    require_admin(user)
    from sentinel.config import load_config

    config = load_config()
    target_tenant = tenant_id or user.tenant_id
    flags = await get_runtime_flags(config, target_tenant)
    return {
        "tenant_id": target_tenant,
        **flags,
    }


# --- Demo Mode ---

@router.post("/demo/start")
async def start_demo(user: User = Depends(get_current_user)):
    """Start demo mode (admin only). Simulates AI events for sales demos."""
    require_admin(user)

    raise HTTPException(
        status_code=400,
        detail="camera_id is required; use POST /api/admin/demo/start/{camera_id}",
    )


@router.post("/demo/start/{camera_id}")
async def start_camera_demo(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Start an isolated simulation on a simulated (virtual) camera.

    Demo mode publishes synthetic frames and alerts. It must never run on a
    real camera, where it would mix fabricated events with genuine footage.
    """
    require_admin(user)
    result = await session.execute(
        select(Camera)
        .join(VirtualStreamConfig, VirtualStreamConfig.camera_id == Camera.id)
        .where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=404,
            detail="Simulated camera not found; demo mode only runs on virtual cameras",
        )
    from sentinel.demo import get_demo

    demo = get_demo(user.tenant_id, camera_id)
    if demo.is_running:
        return {"status": "already_running"}
    demo.start()
    return {"status": "started", "cycle_seconds": 180}


@router.post("/demo/stop/{camera_id}")
async def stop_demo(camera_id: int, user: User = Depends(get_current_user)):
    """Stop demo mode."""
    require_admin(user)
    from sentinel.demo import _demo_instances

    demo = _demo_instances.get((user.tenant_id, camera_id))
    if demo is not None:
        demo.stop()
    return {"status": "stopped"}


@router.get("/demo/status/{camera_id}")
async def demo_status(camera_id: int, user: User = Depends(get_current_user)):
    """Check if demo mode is running."""
    require_admin(user)
    from sentinel.demo import _demo_instances

    demo = _demo_instances.get((user.tenant_id, camera_id))
    return {"running": bool(demo and demo.is_running)}


# --- Audit Log ---

class AuditLogResponse(BaseModel):
    id: int
    tenant_id: int
    user_id: int | None
    action: str
    resource_type: str
    resource_id: str | None
    details: dict | None
    ip_address: str | None
    timestamp: str

    model_config = ConfigDict(from_attributes=True)


@router.get("/audit", response_model=list[AuditLogResponse])
async def list_audit_logs(
    action: str | None = Query(None, description="Filter by action (e.g. login.success)"),
    user_id: int | None = Query(None, description="Filter by user ID"),
    resource_type: str | None = Query(None, description="Filter by resource type"),
    date_from: datetime | None = Query(None, description="Start date (ISO format)"),
    date_to: datetime | None = Query(None, description="End date (ISO format)"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List audit log entries with optional filtering (admin only)."""
    require_admin(user)

    query = select(AuditLog)

    if action is not None:
        query = query.where(AuditLog.action == action)
    if user_id is not None:
        query = query.where(AuditLog.user_id == user_id)
    if resource_type is not None:
        query = query.where(AuditLog.resource_type == resource_type)
    if date_from is not None:
        query = query.where(AuditLog.timestamp >= date_from)
    if date_to is not None:
        query = query.where(AuditLog.timestamp <= date_to)

    query = query.order_by(AuditLog.timestamp.desc()).limit(limit).offset(offset)
    result = await session.execute(query)

    return [
        AuditLogResponse(
            id=entry.id,
            tenant_id=entry.tenant_id,
            user_id=entry.user_id,
            action=entry.action,
            resource_type=entry.resource_type,
            resource_id=entry.resource_id,
            details=entry.details,
            ip_address=entry.ip_address,
            timestamp=entry.timestamp.isoformat() if entry.timestamp else "",
        )
        for entry in result.scalars().all()
    ]
