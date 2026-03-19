"""Admin-only API endpoints — fleet management, config push, user management, audit."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert
from sentinel.models.audit import AuditLog
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.audit import log_audit
from sentinel.utils.security import hash_password

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(user: User) -> User:
    """Raise 403 if user is not admin."""
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


class TenantCreate(BaseModel):
    name: str
    slug: str
    subscription_tier: str = "basic"
    storage_quota_gb: int = 100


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
    tenant_id: int
    email: str
    password: str
    role: str = "owner"

    from pydantic import model_validator

    @model_validator(mode="after")
    def validate_role(self):
        if self.role not in VALID_ROLES:
            raise ValueError(f"role must be one of: {', '.join(sorted(VALID_ROLES))}")
        return self


class UserResponse(BaseModel):
    id: int
    email: str
    role: str
    tenant_id: int
    is_active: bool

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
    limit: int = Query(100, le=500),
    offset: int = Query(0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)
    result = await session.execute(select(Tenant).limit(limit).offset(offset))
    tenants = result.scalars().all()

    summaries = []
    for tenant in tenants:
        cam_count = await session.execute(
            select(func.count(Camera.id)).where(
                Camera.tenant_id == tenant.id,
                Camera.deleted_at.is_(None),
            )
        )
        from datetime import datetime, timedelta, timezone
        cutoff_7d = datetime.now(timezone.utc) - timedelta(days=7)
        alert_count = await session.execute(
            select(func.count(Alert.id)).where(
                Alert.tenant_id == tenant.id,
                Alert.created_at >= cutoff_7d,
            )
        )
        summaries.append(TenantSummary(
            id=tenant.id,
            name=tenant.name,
            slug=tenant.slug,
            subscription_tier=tenant.subscription_tier,
            camera_count=cam_count.scalar() or 0,
            alert_count_7d=alert_count.scalar() or 0,
        ))

    return summaries


# --- User Management ---

@router.post("/users", response_model=UserResponse, status_code=201)
async def create_user(
    body: UserCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)

    # Verify tenant exists
    result = await session.execute(select(Tenant).where(Tenant.id == body.tenant_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Tenant not found")

    new_user = User(
        tenant_id=body.tenant_id,
        email=body.email,
        password_hash=hash_password(body.password),
        role=body.role,
    )
    session.add(new_user)
    await session.flush()
    await log_audit(
        session, user.tenant_id, user.id,
        action="user.create", resource_type="user",
        resource_id=str(new_user.id),
        details={"email": body.email, "role": body.role, "tenant_id": body.tenant_id},
    )
    await session.commit()
    await session.refresh(new_user)
    return new_user


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    tenant_id: int | None = None,
    limit: int = Query(100, le=500),
    offset: int = Query(0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)
    query = select(User)
    if tenant_id is not None:
        query = query.where(User.tenant_id == tenant_id)
    query = query.limit(limit).offset(offset)
    result = await session.execute(query)
    return result.scalars().all()


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_admin(user)
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")

    result = await session.execute(select(User).where(User.id == user_id))
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    await log_audit(
        session, user.tenant_id, user.id,
        action="user.delete", resource_type="user",
        resource_id=str(user_id),
        details={"email": target.email, "role": target.role},
    )
    await session.delete(target)
    await session.commit()


# --- Config Push ---

class ConfigPush(BaseModel):
    """Configuration update to apply to this device."""
    confidence_threshold: float | None = None
    retention_days: int | None = None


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

    import yaml
    from pathlib import Path

    config_path = Path("/opt/sentinel/config/sentinel.yaml")
    if not config_path.exists():
        raise HTTPException(status_code=500, detail="Config file not found")

    with open(config_path) as f:
        config = yaml.safe_load(f) or {}

    changes = {}
    if body.confidence_threshold is not None:
        config.setdefault("inference", {})["confidence_threshold"] = body.confidence_threshold
        changes["confidence_threshold"] = body.confidence_threshold

    if body.retention_days is not None:
        config.setdefault("storage", {})["retention_days"] = body.retention_days
        changes["retention_days"] = body.retention_days

    with open(config_path, "w") as f:
        yaml.dump(config, f, default_flow_style=False)

    return {"status": "applied", "changes": changes}


# --- Pipeline Toggles ---

@router.post("/toggle/save-clips")
async def toggle_save_clips(
    enabled: bool,
    user: User = Depends(get_current_user),
):
    """Toggle clip saving on/off. Takes effect immediately (no restart needed)."""
    require_admin(user)
    import redis as redis_lib
    from sentinel.config import load_config

    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    r.set("sentinel:config:save_clips", "1" if enabled else "0")
    return {"save_clips": enabled}


@router.post("/toggle/detect-all")
async def toggle_detect_all(
    enabled: bool,
    user: User = Depends(get_current_user),
):
    """Toggle detect-all mode. When on, alerts fire on any person/vehicle
    detection even without zones configured."""
    require_admin(user)
    import redis as redis_lib
    from sentinel.config import load_config

    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    r.set("sentinel:config:detect_all", "1" if enabled else "0")
    return {"detect_all": enabled}


@router.get("/toggles")
async def get_toggles(user: User = Depends(get_current_user)):
    """Get current pipeline toggle states."""
    require_admin(user)
    import redis as redis_lib
    from sentinel.config import load_config

    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    save_clips = r.get("sentinel:config:save_clips")
    detect_all = r.get("sentinel:config:detect_all")
    return {
        "save_clips": save_clips != b"0" if save_clips is not None else True,
        "detect_all": detect_all != b"0" if detect_all is not None else True,
    }


# --- Demo Mode ---

@router.post("/demo/start")
async def start_demo(user: User = Depends(get_current_user)):
    """Start demo mode (admin only). Simulates AI events for sales demos."""
    require_admin(user)
    from sentinel.demo import get_demo

    demo = get_demo()
    if demo.is_running:
        return {"status": "already_running"}
    demo.start()
    return {"status": "started", "cycle_seconds": 180}


@router.post("/demo/stop")
async def stop_demo(user: User = Depends(get_current_user)):
    """Stop demo mode."""
    require_admin(user)
    from sentinel.demo import get_demo

    demo = get_demo()
    demo.stop()
    return {"status": "stopped"}


@router.get("/demo/status")
async def demo_status(user: User = Depends(get_current_user)):
    """Check if demo mode is running."""
    require_admin(user)
    from sentinel.demo import get_demo

    demo = get_demo()
    return {"running": demo.is_running}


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
    limit: int = Query(100, le=500),
    offset: int = Query(0),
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
