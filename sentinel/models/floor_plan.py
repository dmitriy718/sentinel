"""3D Digital Twin & Floor Plan Calibration database models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class FloorPlan(Base):
    """2D/3D facility blueprint or site floor plan."""

    __tablename__ = "floor_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    image_url: Mapped[str] = mapped_column(String(512), nullable=False)
    width_meters: Mapped[float] = mapped_column(Float, default=50.0, nullable=False)
    height_meters: Mapped[float] = mapped_column(Float, default=30.0, nullable=False)
    asset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "name": self.name,
            "image_url": self.image_url,
            "width_meters": self.width_meters,
            "height_meters": self.height_meters,
            "created_at": self.created_at.isoformat(),
        }


class CameraCalibration(Base):
    """Homography matrix and 3D pose calibration binding a camera to a floor plan."""

    __tablename__ = "camera_calibrations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id"), nullable=False, index=True
    )
    floor_plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("floor_plans.id"), nullable=False, index=True
    )
    # Stored as JSON 3x3 array [[h00, h01, h02], [h10, h11, h12], [h20, h21, h22]]
    homography_matrix_json: Mapped[str] = mapped_column(Text, nullable=False)
    # Camera position in floor plan coordinates [x, y, z] (meters)
    camera_position_xyz: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Source & destination correspondence points JSON
    points_mapping_json: Mapped[str] = mapped_column(Text, nullable=False)
    is_calibrated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    intrinsics_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    depth_scale_a: Mapped[float | None] = mapped_column(Float, nullable=True)
    depth_scale_b: Mapped[float | None] = mapped_column(Float, nullable=True)
    residual_rmse_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        import json

        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "floor_plan_id": self.floor_plan_id,
            "homography_matrix": json.loads(self.homography_matrix_json),
            "camera_position_xyz": (
                json.loads(self.camera_position_xyz) if self.camera_position_xyz else None
            ),
            "points_mapping": json.loads(self.points_mapping_json),
            "is_calibrated": self.is_calibrated,
            "created_at": self.created_at.isoformat(),
        }
