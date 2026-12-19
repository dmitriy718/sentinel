"""Owner dual-control change requests for camera footage and evidence."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


PENDING = "pending"
APPROVED = "approved"
EXECUTING = "executing"
EXECUTED_PENDING_FINALIZATION = "executed_pending_finalization"
EXECUTED = "executed"
REJECTED = "rejected"
EXPIRED = "expired"
FAILED = "failed"
CANCELLED = "cancelled"

FOOTAGE_CHANGE_STATUSES = frozenset(
    {
        PENDING,
        APPROVED,
        EXECUTING,
        EXECUTED_PENDING_FINALIZATION,
        EXECUTED,
        REJECTED,
        EXPIRED,
        FAILED,
        CANCELLED,
    }
)


class FootageChangeRequest(Base):
    """A requested footage-affecting change awaiting or holding owner approval."""

    __tablename__ = "footage_change_requests"
    __table_args__ = (
        Index("ix_footage_change_requests_tenant_status", "tenant_id", "status"),
        Index("ix_footage_change_requests_due", "status", "execute_after"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    requested_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False
    )
    required_approvals: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    execute_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class FootageChangeApproval(Base):
    """One owner's decision on a footage change request."""

    __tablename__ = "footage_change_approvals"
    __table_args__ = (
        UniqueConstraint("request_id", "user_id", name="uq_footage_change_approval_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("footage_change_requests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    decision: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
