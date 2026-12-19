"""Centralized tenant-scoped query helpers and service-boundary context checks.

Every tenant-owned database lookup should go through ``tenant_select`` or
``get_tenant_entity`` so ``model.tenant_id == tenant_id`` cannot be accidentally
omitted on parent or child tables.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")


def _normalize_tenant_id(tenant_id: int) -> int:
    if isinstance(tenant_id, bool) or not isinstance(tenant_id, int):
        raise ValueError("tenant_id must be an integer")
    if tenant_id <= 0:
        raise ValueError("tenant_id must be a positive integer")
    return tenant_id


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Immutable caller identity bound to a single tenant at service boundaries."""

    tenant_id: int
    user_id: int
    role: str
    is_platform_admin: bool = False

    def __post_init__(self) -> None:
        _normalize_tenant_id(self.tenant_id)
        if isinstance(self.user_id, bool) or not isinstance(self.user_id, int):
            raise ValueError("user_id must be an integer")
        if not isinstance(self.role, str) or not self.role:
            raise ValueError("role must be a non-empty string")

    @classmethod
    def from_user(cls, user: Any) -> TenantContext:
        """Build a ``TenantContext`` from an authenticated ORM ``User``."""
        if user is None:
            raise ValueError("Authenticated user is required to build TenantContext")
        return cls(
            tenant_id=int(user.tenant_id),
            user_id=int(user.id),
            role=str(user.role),
            is_platform_admin=bool(getattr(user, "is_platform_admin", False)),
        )

    def select(self, model: type[T], *criteria: Any) -> Select[tuple[T]]:
        """Build a ``SELECT`` statement strictly scoped to this context's tenant."""
        return tenant_select(model, self.tenant_id, *criteria)

    async def get(
        self,
        session: AsyncSession,
        model: type[T],
        entity_id: Any,
        *,
        not_deleted: bool = False,
    ) -> T | None:
        """Load a single entity strictly scoped to this context's tenant."""
        return await get_tenant_entity(
            session,
            model,
            entity_id,
            self.tenant_id,
            not_deleted=not_deleted,
        )

    def assert_match(self, entity: Any, *, resource: str = "resource") -> Any:
        """Assert that ``entity`` belongs to this context's tenant."""
        return assert_tenant_match(entity, self.tenant_id, resource=resource)


def tenant_select(model: type[T], tenant_id: int, *criteria: Any) -> Select[tuple[T]]:
    """Return ``select(model).where(model.tenant_id == tenant_id, *criteria)``."""
    tid = _normalize_tenant_id(tenant_id)
    tenant_col = getattr(model, "tenant_id", None)
    if tenant_col is None:
        raise TypeError(f"{model.__name__} does not define a tenant_id column")
    return select(model).where(tenant_col == tid, *criteria)


async def get_tenant_entity(
    session: AsyncSession,
    model: type[T],
    entity_id: Any,
    tenant_id: int,
    *,
    not_deleted: bool = False,
) -> T | None:
    """Return a single ``model`` row strictly scoped to ``tenant_id``, or ``None``.

    When ``not_deleted=True`` and the model exposes ``deleted_at``, soft-deleted
    rows are excluded automatically.
    """
    tid = _normalize_tenant_id(tenant_id)
    if entity_id is None or isinstance(entity_id, bool):
        return None
    id_col = getattr(model, "id", None)
    criteria: list[Any] = []
    if id_col is not None:
        criteria.append(id_col == entity_id)
    else:
        # Tenant-keyed singleton models (e.g. FaceSettings) use tenant_id as PK.
        try:
            if int(entity_id) != tid:
                return None
        except (TypeError, ValueError):
            return None
    if not_deleted and hasattr(model, "deleted_at"):
        criteria.append(model.deleted_at.is_(None))
    stmt = tenant_select(model, tid, *criteria)
    return (await session.execute(stmt)).scalar_one_or_none()


def assert_tenant_match(
    entity: Any,
    tenant_id: int,
    *,
    resource: str = "resource",
) -> Any:
    """Verify ``entity.tenant_id == tenant_id`` at a service boundary.

    Raises ``ValueError`` if the entity is missing or lacks ``tenant_id`` and
    ``PermissionError`` if the entity belongs to another tenant.
    """
    tid = _normalize_tenant_id(tenant_id)
    if entity is None:
        raise ValueError(f"{resource} not found")
    if not hasattr(entity, "tenant_id"):
        raise ValueError(f"{resource} does not have a tenant_id attribute")
    entity_tid = entity.tenant_id
    if entity_tid is None or isinstance(entity_tid, bool) or int(entity_tid) != tid:
        raise PermissionError(f"{resource} does not belong to tenant {tid}")
    return entity
