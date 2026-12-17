"""Zone model — a polygon region on a camera with a purpose."""

from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Zone(Base):
    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("camera_profiles.id", ondelete="CASCADE"),
        nullable=True, default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    zone_type: Mapped[str] = mapped_column(String(50), nullable=False)
    polygon: Mapped[list] = mapped_column(JSON, nullable=False)
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    zone_mode: Mapped[str] = mapped_column(String(24), default="2d_ground")
    z_min_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    z_max_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    sensor_source: Mapped[str] = mapped_column(String(24), default="optical")
