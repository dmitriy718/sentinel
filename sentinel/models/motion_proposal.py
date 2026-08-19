"""Adaptive Frame Sampling and Low-Res Motion Proposal database models."""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, func
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class MotionProposalConfig(Base):
    """Configuration for adaptive frame sampling and low-resolution motion proposal."""

    __tablename__ = "motion_proposal_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id"), nullable=False, unique=True, index=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    grid_width: Mapped[int] = mapped_column(Integer, default=64, nullable=False)
    grid_height: Mapped[int] = mapped_column(Integer, default=36, nullable=False)
    motion_energy_threshold: Mapped[float] = mapped_column(Float, default=0.015, nullable=False)
    min_motion_area_pixels: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    force_keyframe_interval_sec: Mapped[float] = mapped_column(Float, default=5.0, nullable=False)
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
            "camera_id": self.camera_id,
            "is_enabled": self.is_enabled,
            "grid_width": self.grid_width,
            "grid_height": self.grid_height,
            "motion_energy_threshold": self.motion_energy_threshold,
            "min_motion_area_pixels": self.min_motion_area_pixels,
            "force_keyframe_interval_sec": self.force_keyframe_interval_sec,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
