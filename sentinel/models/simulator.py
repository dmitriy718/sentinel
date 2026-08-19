"""Built-in Virtual Stream Simulator database models."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class VirtualStreamConfig(Base):
    """Configuration for synthetic camera stream simulation."""

    __tablename__ = "virtual_stream_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id"), nullable=False, unique=True, index=True
    )
    scenario: Mapped[str] = mapped_column(String(64), default="perimeter_intrusion", nullable=False)
    fps: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    width: Mapped[int] = mapped_column(Integer, default=1280, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=720, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    include_ground_truth_overlay: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "scenario": self.scenario,
            "fps": self.fps,
            "width": self.width,
            "height": self.height,
            "is_active": self.is_active,
            "include_ground_truth_overlay": self.include_ground_truth_overlay,
        }
