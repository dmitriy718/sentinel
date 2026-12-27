"""Decentralized Sentinel Mesh database models."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class MeshNode(Base):
    """Cluster peer node in the decentralized edge mesh."""

    __tablename__ = "mesh_nodes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "node_id", name="uq_mesh_nodes_tenant_node"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    hostname: Mapped[str] = mapped_column(String(100), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=8000, nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="follower", nullable=False)
    current_term: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    voted_for: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fencing_token: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    capacity_streams: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class MeshStreamLease(Base):
    """Distributed camera stream lease assigned to an edge node."""

    __tablename__ = "mesh_stream_leases"
    __table_args__ = (
        UniqueConstraint("camera_id", name="uq_mesh_stream_leases_camera"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assigned_node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    primary_node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    is_failover_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fencing_token: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    handoff_status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    handoff_target_node_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    handoff_acked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
