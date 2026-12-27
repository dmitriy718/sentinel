"""Multi-Camera Re-Identification models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Integer, JSON, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class GlobalTrack(Base):
    """Global track spanning across multiple cameras."""

    __tablename__ = "global_tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    global_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="person")
    first_seen_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    last_seen_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False, index=True
    )
    total_sightings: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    feature_vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    track_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class CameraHandover(Base):
    """Handover transition event of a target between two cameras."""

    __tablename__ = "camera_handovers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    global_track_id: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True
    )
    from_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    to_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    handover_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False, index=True
    )
    similarity_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    transit_duration_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0
    )


class CameraTopologyEdge(Base):
    """Adjacency and expected transition constraints between two cameras."""

    __tablename__ = "camera_topology_edges"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "from_camera_id",
            "to_camera_id",
            name="uq_camera_topology_edges_tenant_from_to",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    from_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    to_camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    min_transit_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_transit_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=300.0
    )
    distance_meters: Mapped[float | None] = mapped_column(Float, nullable=True)
