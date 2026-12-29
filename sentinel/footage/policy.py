"""Who may change camera footage, and how many owners must agree."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.user import User

FOOTAGE_OWNER_ROLE = "owner"
PENDING_REQUEST_TTL = timedelta(hours=72)
RETENTION_MIN_DAYS = 7
RETENTION_MAX_DAYS = 365
RETENTION_DECREASE_DELAY = timedelta(days=7)
OWNER_REMOVAL_DELAY = timedelta(days=7)
MAX_REQUIRED_APPROVALS = 2


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes even for timezone-aware columns."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def is_footage_owner(user: User) -> bool:
    """Only active tenant owners may request or approve footage changes.

    Admins and platform administrators are deliberately excluded: footage is
    evidence and is read-only to everyone except the tenant's owners.
    """
    return (
        bool(user.is_active)
        and user.role == FOOTAGE_OWNER_ROLE
        and not bool(getattr(user, "is_platform_admin", False))
    )


def require_footage_owner(user: User) -> User:
    if not is_footage_owner(user):
        from fastapi import HTTPException, status  # noqa: PLC0415

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant owners can change camera footage",
        )
    return user


def approvals_required(owner_count: int) -> int:
    """One owner acts alone; with two or more owners any two must agree."""
    return 1 if owner_count <= 1 else MAX_REQUIRED_APPROVALS


async def active_owner_ids(session: AsyncSession, tenant_id: int) -> set[int]:
    result = await session.execute(
        select(User.id).where(
            User.tenant_id == tenant_id,
            User.role == FOOTAGE_OWNER_ROLE,
            User.is_active.is_(True),
            User.is_platform_admin.is_(False),
        )
    )
    return set(result.scalars().all())
