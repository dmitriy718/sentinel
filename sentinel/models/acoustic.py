"""Multi-Modal Acoustic Anomaly Detection database models."""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class AcousticConfig(Base):
    """Configuration for camera audio stream anomaly inference."""

    __tablename__ = "acoustic_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id"), nullable=False, unique=True, index=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sensitivity_level: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)  # low, medium, high
    detect_gunshot: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    detect_glass_break: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    detect_alarm: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    detect_screaming: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    min_confidence_threshold: Mapped[float] = mapped_column(Float, default=0.75, nullable=False)
    doa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    array_geometry_json: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    camera_hfov_deg: Mapped[float] = mapped_column(Float, default=90.0, nullable=False)
    boresight_yaw_deg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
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
            "sensitivity_level": self.sensitivity_level,
            "detect_gunshot": self.detect_gunshot,
            "detect_glass_break": self.detect_glass_break,
            "detect_alarm": self.detect_alarm,
            "detect_screaming": self.detect_screaming,
            "min_confidence_threshold": self.min_confidence_threshold,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class AcousticEventLog(Base):
    """Log of detected acoustic anomalies and vision correlation."""

    __tablename__ = "acoustic_event_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id"), nullable=False, index=True
    )
    anomaly_type: Mapped[str] = mapped_column(String(32), nullable=False)  # gunshot, glass_break, alarm, screaming
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    decibel_level: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    correlated_alert_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    doa_azimuth_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    doa_uncertainty_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    corroboration_dt_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    corroborated_track_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "anomaly_type": self.anomaly_type,
            "confidence": round(self.confidence, 4),
            "decibel_level": round(self.decibel_level, 2),
            "correlated_alert_id": self.correlated_alert_id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
