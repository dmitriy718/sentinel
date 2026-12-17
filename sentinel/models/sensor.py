"""Sentinel 4.0 multi-modal sensor, tamper, and Digital Twin asset models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TamperEvent(Base):
    """GPU optical-flow camera tamper, IR blind, spray, or loop-replay incident."""

    __tablename__ = "tamper_events"
    __table_args__ = (
        Index("ix_tamper_events_tenant_camera_created", "tenant_id", "camera_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tamper_type: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="high")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tile_mask_json: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
    loop_lag_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class RadarSensor(Base):
    """60 GHz FMCW mmWave radar sensor configuration for spatial and privacy fusion."""

    __tablename__ = "radar_sensors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    floor_plan_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("floor_plans.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    endpoint_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    protocol: Mapped[str] = mapped_column(String(24), nullable=False, default="ti_tlv_tcp")
    extrinsics_se3_json: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    privacy_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class ThermalConfig(Base):
    """LWIR radiometric thermal sensor calibration and ONVIF PTZ slew coupling."""

    __tablename__ = "thermal_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    radiometric_format: Mapped[str] = mapped_column(
        String(32), nullable=False, default="none"
    )
    gain_k_per_count: Mapped[float] = mapped_column(Float, nullable=False, default=0.04)
    offset_k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    emissivity: Mapped[float] = mapped_column(Float, nullable=False, default=0.95)
    alarm_temp_c: Mapped[float] = mapped_column(Float, nullable=False, default=65.0)
    coupled_ptz_camera_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True
    )
    homography_to_optical_json: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class DigitalTwinAsset(Base):
    """Tenant-scoped uploaded floor plan image or validated self-contained binary GLB."""

    __tablename__ = "digital_twin_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    media_type: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
