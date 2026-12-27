"""Admin-only API endpoints — fleet management, config push, user management, audit."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession
import yaml

from sentinel.api.deps import get_current_user, get_db_session, require_platform_admin
from sentinel.config import SentinelConfig, load_config
from sentinel.footage.policy import active_owner_ids
from sentinel.models.alert import Alert
from sentinel.models.audit import AuditLog
from sentinel.models.camera import Camera
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.auth_session import AuthSession
from sentinel.services import session_revocation
from sentinel.startup_validation import validate_startup_config
from sentinel.utils.audit import log_audit
from sentinel.utils.config_file import get_config_path, update_config_file
from sentinel.utils.network import redact_url_credentials
from sentinel.utils.runtime_flags import get_runtime_flags, set_runtime_flag
from sentinel.utils.security import hash_password
from sentinel.utils.passwords import (
    password_policy_message,
    validate_password_policy,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

_IDEMPOTENCY_LOCKS: dict[tuple[int, str, str], asyncio.Lock] = {}
_SENSITIVE_KEY_MARKERS = (
    "password",
    "secret",
    "token",
    "api_key",
    "private_key",
    "credential",
    "dsn",
)


def _get_idempotency_lock(
    tenant_id: int, endpoint: str, execution_id: str
) -> asyncio.Lock:
    """Return a per-execution-key lock to serialize concurrent duplicate requests."""
    if len(_IDEMPOTENCY_LOCKS) > 2048:
        unlocked = [k for k, lk in _IDEMPOTENCY_LOCKS.items() if not lk.locked()]
        for key in unlocked[:1024]:
            _IDEMPOTENCY_LOCKS.pop(key, None)
    key = (tenant_id, endpoint, execution_id)
    lock = _IDEMPOTENCY_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _IDEMPOTENCY_LOCKS[key] = lock
    return lock


async def _find_idempotent_audit(
    session: AsyncSession,
    *,
    tenant_id: int,
    action: str,
    endpoint: str,
    execution_id: str,
) -> AuditLog | None:
    """Look up a previously committed audit-linked outcome for (tenant_id, endpoint, execution_id)."""
    result = await session.execute(
        select(AuditLog)
        .where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.action == action,
        )
        .order_by(AuditLog.id.desc())
        .limit(500)
    )
    for row in result.scalars().all():
        details = row.details if isinstance(row.details, dict) else None
        if (
            details is not None
            and details.get("execution_id") == execution_id
            and details.get("endpoint") == endpoint
            and isinstance(details.get("outcome"), dict)
        ):
            return row
    return None


def _redact_config_value(key: str, value: Any) -> Any:
    """Recursively redact sensitive keys and URL credentials for audit storage."""
    lowered = key.lower()
    if any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS):
        return "<redacted>"
    if isinstance(value, dict):
        return {str(k): _redact_config_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_config_value(key, item) for item in value]
    if isinstance(value, str) and "://" in value:
        return redact_url_credentials(value)
    return value


def _load_yaml_config_dict(path: Path) -> dict[str, Any]:
    """Read and parse the raw YAML mapping from disk without mutating it."""
    if not path.is_file():
        raise FileNotFoundError(f"Sentinel config file not found: {path}")
    with path.open(encoding="utf-8") as source:
        data = yaml.safe_load(source) or {}
    if not isinstance(data, dict):
        raise ValueError("Sentinel config root must be a mapping")
    return data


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

def _supports_for_update(session: AsyncSession) -> bool:
    bind = session.get_bind()
    return bind is not None and bind.dialect.name != "sqlite"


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

    # Verify tenant exists (lock tenant row on non-SQLite when bootstrapping owner)
    tenant_stmt = select(Tenant).where(Tenant.id == target_tenant_id)
    if body.role == "owner" and _supports_for_update(session):
        tenant_stmt = tenant_stmt.with_for_update()
    result = await session.execute(tenant_stmt)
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
    tenant_id: int | None = Query(None, ge=1),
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

    target_stmt = select(User).where(User.id == user_id)
    if _supports_for_update(session):
        target_stmt = target_stmt.with_for_update()
    target = (await session.execute(target_stmt)).scalar_one_or_none()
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
            remaining_stmt = select(User.id).where(
                User.is_platform_admin.is_(True),
                User.is_active.is_(True),
                User.id != target.id,
            )
            if _supports_for_update(session):
                remaining_stmt = remaining_stmt.with_for_update()
            remaining_ids = (await session.execute(remaining_stmt)).scalars().all()
            if len(remaining_ids) < 1:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot deactivate the last active platform administrator",
                )
        if target.role == "owner" and body.is_active is False and target.is_active:
            if _supports_for_update(session):
                await session.execute(
                    select(User.id)
                    .where(
                        User.tenant_id == target.tenant_id,
                        User.role == "owner",
                        User.is_active.is_(True),
                    )
                    .with_for_update()
                )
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
    dry_run: bool | None = Query(default=None),
    execution_id: str | None = Query(default=None, max_length=128),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _require_platform_or_tenant_owner(user)

    explicit_key = (execution_id or idempotency_key or x_idempotency_key or "").strip() or None
    exec_id = explicit_key or f"exec_{uuid.uuid4().hex[:16]}"
    is_dry_run = bool(dry_run)
    return_json_outcome = (dry_run is not None) or (explicit_key is not None)
    endpoint = f"DELETE /api/admin/users/{user_id}"

    async def _execute_delete() -> Response:
        if user_id == user.id:
            raise HTTPException(status_code=400, detail="Cannot delete yourself")

        target_stmt = select(User).where(User.id == user_id)
        if _supports_for_update(session):
            target_stmt = target_stmt.with_for_update()
        result = await session.execute(target_stmt)
        target = result.scalar_one_or_none()
        if target is None:
            raise HTTPException(status_code=404, detail="User not found")

        if not user.is_platform_admin:
            if target.tenant_id != user.tenant_id or target.is_platform_admin:
                raise HTTPException(status_code=403, detail="Cannot delete this user")

        if not is_dry_run and explicit_key is not None:
            existing_audit = await _find_idempotent_audit(
                session,
                tenant_id=target.tenant_id,
                action="user.deactivate",
                endpoint=endpoint,
                execution_id=exec_id,
            )
            if existing_audit is not None:
                cached = dict(existing_audit.details["outcome"])
                return JSONResponse(
                    status_code=200,
                    content=cached,
                    headers={
                        "X-Execution-Id": exec_id,
                        "X-Audit-Log-Id": str(existing_audit.id),
                        "X-Postcondition-Ok": str(bool(cached.get("postcondition_ok", True))).lower(),
                        "X-Idempotent-Replay": "true",
                    },
                )

        blocked_by_quorum = False
        block_status_code = 403
        block_reason: str | None = None

        if not user.is_platform_admin and target.role == "owner":
            blocked_by_quorum = True
            block_status_code = 403
            block_reason = "Removing an owner requires the footage owner quorum workflow"

        if not blocked_by_quorum and target.is_platform_admin:
            remaining_stmt = select(User.id).where(
                User.is_platform_admin.is_(True),
                User.is_active.is_(True),
                User.id != target.id,
            )
            if _supports_for_update(session):
                remaining_stmt = remaining_stmt.with_for_update()
            remaining_ids = (await session.execute(remaining_stmt)).scalars().all()
            if len(remaining_ids) < 1:
                blocked_by_quorum = True
                block_status_code = 409
                block_reason = "Cannot deactivate the last active platform administrator"

        if not blocked_by_quorum and target.role == "owner" and target.is_active:
            if _supports_for_update(session):
                await session.execute(
                    select(User.id)
                    .where(
                        User.tenant_id == target.tenant_id,
                        User.role == "owner",
                        User.is_active.is_(True),
                    )
                    .with_for_update()
                )
            remaining_owners = await active_owner_ids(session, target.tenant_id)
            remaining_owners.discard(target.id)
            if len(remaining_owners) <= 1:
                # Going from two owners to one would let a single owner change
                # footage alone. Removing an owner is the tenant owners' decision.
                blocked_by_quorum = True
                block_status_code = 403
                block_reason = (
                    "Platform administrators cannot deactivate this owner: it would remove "
                    "two-owner approval or leave the tenant without an owner"
                )

        active_sessions_result = await session.execute(
            select(func.count(AuthSession.id)).where(
                AuthSession.user_id == target.id,
                AuthSession.revoked_at.is_(None),
            )
        )
        active_sessions_count = int(active_sessions_result.scalar() or 0)

        if is_dry_run:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "dry_run",
                    "dry_run": True,
                    "execution_id": exec_id,
                    "user_id": target.id,
                    "target_user": {
                        "id": target.id,
                        "email": target.email,
                        "role": target.role,
                        "tenant_id": target.tenant_id,
                        "is_active": target.is_active,
                        "is_platform_admin": target.is_platform_admin,
                    },
                    "active_sessions": active_sessions_count,
                    "blocked_by_quorum": blocked_by_quorum,
                    "block_reason": block_reason,
                    "would_deactivate": bool(target.is_active and not blocked_by_quorum),
                    "audit_log_id": None,
                },
                headers={"X-Execution-Id": exec_id},
            )

        if blocked_by_quorum:
            raise HTTPException(
                status_code=block_status_code,
                detail=block_reason or "Deactivation blocked by quorum policy",
            )

        target.is_active = False
        target.token_version += 1
        revoke_result = await session.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == target.id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        revoked_sessions = int(
            revoke_result.rowcount
            if revoke_result.rowcount is not None and revoke_result.rowcount >= 0
            else active_sessions_count
        )
        await session.flush()

        # Postcondition verification: target user is no longer active and has zero active sessions.
        post_user = (
            await session.execute(select(User.is_active).where(User.id == user_id))
        ).scalar_one_or_none()
        remaining_sessions = int(
            (
                await session.execute(
                    select(func.count(AuthSession.id)).where(
                        AuthSession.user_id == target.id,
                        AuthSession.revoked_at.is_(None),
                    )
                )
            ).scalar()
            or 0
        )
        postcondition_ok = (post_user is None or post_user is False) and remaining_sessions == 0

        base_details: dict[str, Any] = {
            "email": target.email,
            "role": target.role,
            "execution_id": exec_id,
            "endpoint": endpoint,
            "postcondition_ok": postcondition_ok,
            "revoked_sessions": revoked_sessions,
        }
        audit_entry = AuditLog(
            tenant_id=target.tenant_id,
            user_id=user.id,
            action="user.deactivate",
            resource_type="user",
            resource_id=str(user_id),
            details=base_details,
            timestamp=datetime.now(timezone.utc),
        )
        session.add(audit_entry)
        await session.flush()

        outcome: dict[str, Any] = {
            "status": "deactivated",
            "user_id": target.id,
            "email": target.email,
            "role": target.role,
            "dry_run": False,
            "execution_id": exec_id,
            "postcondition_ok": postcondition_ok,
            "revoked_sessions": revoked_sessions,
            "audit_log_id": audit_entry.id,
        }
        audit_entry.details = {**base_details, "outcome": outcome}
        await session.commit()
        await notify_user_sessions_changed(target.id)

        headers = {
            "X-Execution-Id": exec_id,
            "X-Audit-Log-Id": str(audit_entry.id),
            "X-Postcondition-Ok": str(postcondition_ok).lower(),
        }
        if return_json_outcome:
            return JSONResponse(status_code=200, content=outcome, headers=headers)
        return Response(status_code=204, headers=headers)

    if not is_dry_run and explicit_key is not None:
        async with _get_idempotency_lock(user.tenant_id, endpoint, exec_id):
            return await _execute_delete()
    return await _execute_delete()


# --- Config Push ---

class ConfigPush(BaseModel):
    """Configuration update to apply to this device."""
    confidence_threshold: float | None = Field(default=None, ge=0.05, le=0.99)
    retention_days: int | None = Field(default=None, ge=7, le=365)
    dry_run: bool = False
    execution_id: str | None = Field(default=None, max_length=128)


@router.post("/config/push")
async def push_config(
    body: ConfigPush,
    dry_run: bool = Query(default=False),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Push configuration updates to this device (admin only).

    Supports dry-run previews, idempotent execution IDs, startup-config
    validation, atomic disk replacement, reload postcondition verification,
    and audit-linked outcomes.
    """
    require_admin(user)

    effective_dry_run = bool(body.dry_run or dry_run)
    explicit_key = (
        body.execution_id or idempotency_key or x_idempotency_key or ""
    ).strip() or None
    exec_id = explicit_key or f"exec_{uuid.uuid4().hex[:16]}"
    endpoint = "POST /api/admin/config/push"

    changes: dict[str, Any] = {}
    sections: dict[str, dict[str, object]] = {}
    if body.confidence_threshold is not None:
        sections.setdefault("inference", {})["confidence_threshold"] = (
            body.confidence_threshold
        )
        changes["confidence_threshold"] = body.confidence_threshold

    if body.retention_days is not None:
        sections.setdefault("storage", {})["retention_days"] = body.retention_days
        changes["retention_days"] = body.retention_days

    async def _execute_push() -> JSONResponse:
        if not effective_dry_run and explicit_key is not None:
            existing_audit = await _find_idempotent_audit(
                session,
                tenant_id=user.tenant_id,
                action="admin.config_push",
                endpoint=endpoint,
                execution_id=exec_id,
            )
            if existing_audit is not None:
                cached = dict(existing_audit.details["outcome"])
                return JSONResponse(
                    status_code=200,
                    content=cached,
                    headers={
                        "X-Execution-Id": exec_id,
                        "X-Audit-Log-Id": str(existing_audit.id),
                        "X-Postcondition-Ok": str(bool(cached.get("postcondition_ok", True))).lower(),
                        "X-Idempotent-Replay": "true",
                    },
                )

        config_path = get_config_path()
        try:
            current_raw = await asyncio.to_thread(_load_yaml_config_dict, config_path)
            current_cfg = SentinelConfig(**current_raw)
        except (FileNotFoundError, ValueError, yaml.YAMLError, OSError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        candidate_raw = copy.deepcopy(current_raw)
        for section, values in sections.items():
            target_section = candidate_raw.setdefault(section, {})
            if not isinstance(target_section, dict):
                raise HTTPException(
                    status_code=409,
                    detail=f"Sentinel config section is invalid: {section}",
                )
            target_section.update(values)

        try:
            candidate_cfg = SentinelConfig(**candidate_raw)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        validation_report = await asyncio.to_thread(
            validate_startup_config,
            candidate_cfg,
            role="api",
            check_models=False,
        )

        diff: dict[str, dict[str, Any]] = {}
        before_summary: dict[str, Any] = {}
        after_summary: dict[str, Any] = {}
        if body.confidence_threshold is not None:
            before_val = current_cfg.inference.confidence_threshold
            after_val = candidate_cfg.inference.confidence_threshold
            diff["confidence_threshold"] = {
                "before": before_val,
                "after": after_val,
                "changed": before_val != after_val,
            }
            before_summary["confidence_threshold"] = before_val
            after_summary["confidence_threshold"] = after_val
        if body.retention_days is not None:
            before_val = current_cfg.storage.retention_days
            after_val = candidate_cfg.storage.retention_days
            diff["retention_days"] = {
                "before": before_val,
                "after": after_val,
                "changed": before_val != after_val,
            }
            before_summary["retention_days"] = before_val
            after_summary["retention_days"] = after_val

        if effective_dry_run:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "dry_run",
                    "dry_run": True,
                    "execution_id": exec_id,
                    "changes": changes,
                    "diff": diff,
                    "validation_ok": validation_report.ok,
                    "validation_errors": [f.to_dict() for f in validation_report.errors],
                    "validation_warnings": [f.to_dict() for f in validation_report.warnings],
                    "postcondition_ok": validation_report.ok,
                    "audit_log_id": None,
                },
                headers={"X-Execution-Id": exec_id},
            )

        if not validation_report.ok:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Candidate configuration failed startup validation",
                    "errors": [f.to_dict() for f in validation_report.errors],
                },
            )

        try:
            if sections:
                await asyncio.to_thread(update_config_file, sections)
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Postcondition reload check: re-parse config from disk and verify pushed values match.
        postcondition_errors: list[str] = []
        try:
            reloaded = await asyncio.to_thread(load_config, config_path)
            if (
                body.confidence_threshold is not None
                and abs(reloaded.inference.confidence_threshold - body.confidence_threshold) > 1e-9
            ):
                postcondition_errors.append(
                    f"reloaded inference.confidence_threshold={reloaded.inference.confidence_threshold} "
                    f"!= pushed {body.confidence_threshold}"
                )
            if (
                body.retention_days is not None
                and reloaded.storage.retention_days != body.retention_days
            ):
                postcondition_errors.append(
                    f"reloaded storage.retention_days={reloaded.storage.retention_days} "
                    f"!= pushed {body.retention_days}"
                )
        except Exception as exc:
            postcondition_errors.append(f"reload failed: {exc}")

        postcondition_ok = len(postcondition_errors) == 0

        redacted_before = _redact_config_value("before", before_summary)
        redacted_after = _redact_config_value("after", after_summary)
        base_details: dict[str, Any] = {
            "execution_id": exec_id,
            "endpoint": endpoint,
            "changes": _redact_config_value("changes", changes),
            "before": redacted_before,
            "after": redacted_after,
            "diff": _redact_config_value("diff", diff),
            "postcondition_ok": postcondition_ok,
            "postcondition_errors": postcondition_errors,
        }
        audit_entry = AuditLog(
            tenant_id=user.tenant_id,
            user_id=user.id,
            action="admin.config_push",
            resource_type="config",
            resource_id=exec_id,
            details=base_details,
            timestamp=datetime.now(timezone.utc),
        )
        session.add(audit_entry)
        await session.flush()

        outcome: dict[str, Any] = {
            "status": "applied",
            "changes": changes,
            "diff": diff,
            "dry_run": False,
            "execution_id": exec_id,
            "postcondition_ok": postcondition_ok,
            "audit_log_id": audit_entry.id,
        }
        if postcondition_errors:
            outcome["postcondition_errors"] = postcondition_errors

        audit_entry.details = {**base_details, "outcome": outcome}
        await session.commit()

        return JSONResponse(
            status_code=200,
            content=outcome,
            headers={
                "X-Execution-Id": exec_id,
                "X-Audit-Log-Id": str(audit_entry.id),
                "X-Postcondition-Ok": str(postcondition_ok).lower(),
            },
        )

    if not effective_dry_run and explicit_key is not None:
        async with _get_idempotency_lock(user.tenant_id, endpoint, exec_id):
            return await _execute_push()
    return await _execute_push()


# --- Pipeline Toggles ---

@router.post("/toggle/save-clips")
async def toggle_save_clips(
    enabled: bool,
    tenant_id: int | None = Query(None, ge=1),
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
    target_tenant = tenant_id if tenant_id is not None else user.tenant_id
    await set_runtime_flag(config, target_tenant, "save_clips", enabled)
    return {"tenant_id": target_tenant, "save_clips": enabled}


@router.post("/toggle/detect-all")
async def toggle_detect_all(
    enabled: bool,
    tenant_id: int | None = Query(None, ge=1),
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
    target_tenant = tenant_id if tenant_id is not None else user.tenant_id
    await set_runtime_flag(config, target_tenant, "detect_all", enabled)
    return {"tenant_id": target_tenant, "detect_all": enabled}


@router.get("/toggles")
async def get_toggles(
    tenant_id: int | None = Query(None, ge=1),
    user: User = Depends(get_current_user),
):
    """Get current pipeline toggle states."""
    require_admin(user)
    from sentinel.config import load_config

    config = load_config()
    target_tenant = tenant_id if tenant_id is not None else user.tenant_id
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
