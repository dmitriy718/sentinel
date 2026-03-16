"""HeatmapData model — accumulated detection density per camera grid cell."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class HeatmapData(Base):
    __tablename__ = "heatmap_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, index=True
    )
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    grid_rows: Mapped[int] = mapped_column(Integer, default=20)
    grid_cols: Mapped[int] = mapped_column(Integer, default=20)
    grid_data: Mapped[list] = mapped_column(JSON, nullable=False)
    total_detections: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
