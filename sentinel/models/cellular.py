"""Low-Bandwidth Cellular Mode database models."""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class CellularModeConfig(Base):
    """Configuration for low-bandwidth cellular / solar edge operation."""

    __tablename__ = "cellular_mode_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, unique=True, index=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    monthly_quota_bytes: Mapped[int] = mapped_column(BigInteger, default=5 * 1024 * 1024 * 1024, nullable=False)  # 5 GB
    bytes_used_current_month: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    quota_reset_day: Mapped[int] = mapped_column(Integer, default=1, nullable=False)  # 1st of month
    sync_window_start_hour_utc: Mapped[int] = mapped_column(Integer, default=2, nullable=False)  # 02:00 UTC
    sync_window_end_hour_utc: Mapped[int] = mapped_column(Integer, default=5, nullable=False)  # 05:00 UTC
    allow_highres_on_demand: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    max_thumbnail_width: Mapped[int] = mapped_column(Integer, default=160, nullable=False)
    max_thumbnail_quality: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    high_priority_severities_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "is_enabled": self.is_enabled,
            "monthly_quota_bytes": self.monthly_quota_bytes,
            "bytes_used_current_month": self.bytes_used_current_month,
            "quota_reset_day": self.quota_reset_day,
            "sync_window_start_hour_utc": self.sync_window_start_hour_utc,
            "sync_window_end_hour_utc": self.sync_window_end_hour_utc,
            "allow_highres_on_demand": self.allow_highres_on_demand,
            "max_thumbnail_width": self.max_thumbnail_width,
            "max_thumbnail_quality": self.max_thumbnail_quality,
            "high_priority_severities_only": self.high_priority_severities_only,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class DeferredClipRequest(Base):
    """Queue for deferred on-demand high-resolution clip transmissions."""

    __tablename__ = "deferred_clip_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    alert_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    camera_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    requested_by_user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)  # pending, uploading, completed, failed
    byte_size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "alert_id": self.alert_id,
            "camera_id": self.camera_id,
            "requested_by_user_id": self.requested_by_user_id,
            "status": self.status,
            "byte_size": self.byte_size,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }
