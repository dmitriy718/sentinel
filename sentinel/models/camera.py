"""Camera model — belongs to a tenant, represents a physical camera."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Camera(Base):
    __tablename__ = "cameras"
    __table_args__ = (
        Index("ix_cameras_tenant_online", "tenant_id", "is_online"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_uri: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_fingerprint: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    resolution: Mapped[str] = mapped_column(String(20), default="1920x1080")
    fps: Mapped[int] = mapped_column(Integer, default=30)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    site_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sites.id", ondelete="SET NULL"), nullable=True
    )
    # public_facing | employee_only | consented_population | residential_private
    audience: Mapped[str] = mapped_column(String(24), default="public_facing")
    face_recognition_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    decode_backend: Mapped[str] = mapped_column(String(32), default="auto")
    boot_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)
