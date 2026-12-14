"""Shared helpers for footage-integrity tests: multi-owner tenants."""

from __future__ import annotations

from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


async def seed_tenant(
    engine,
    slug: str,
    users: list[tuple[str, str]],
    *,
    retention_days: int = 30,
    platform_admin_email: str | None = None,
) -> tuple[int, dict[str, int], int]:
    """Create a tenant with users [(email, role)] and one camera.

    Returns (tenant_id, {email: user_id}, camera_id).
    """
    async for session in get_session(engine):
        tenant = Tenant(name=slug, slug=slug, retention_days=retention_days)
        session.add(tenant)
        await session.flush()
        ids: dict[str, int] = {}
        for email, role in users:
            user = User(
                tenant_id=tenant.id,
                email=email,
                password_hash=hash_password("password123"),
                role=role,
                is_platform_admin=(email == platform_admin_email),
            )
            session.add(user)
            await session.flush()
            ids[email] = user.id
        camera = Camera(
            tenant_id=tenant.id, name=f"{slug}-cam", source_type="usb", source_uri="/dev/video0"
        )
        session.add(camera)
        await session.commit()
        return tenant.id, ids, camera.id
    raise RuntimeError("unreachable")


async def load_user(engine, user_id: int) -> User:
    async for session in get_session(engine):
        user = await session.get(User, user_id)
        session.expunge(user)
        return user
    raise RuntimeError("unreachable")
