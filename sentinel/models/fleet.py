"""Sentinel 4.0 fleet OTA, DP-FedAvg calibration, and E2EE key-envelope models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class FleetOTABundle(Base):
    """Signed TUF-style OTA bundle state anchored by monotonic anti-rollback sequence."""

    __tablename__ = "fleet_ota_bundles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    bundle_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    ota_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    target_version: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_b64: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_quorum")
    change_request_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("footage_change_requests.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class DPFederatedRound(Base):
    """Differentially private federated calibration aggregation round ledger."""

    __tablename__ = "dp_federated_rounds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scorer_version: Mapped[str] = mapped_column(String(64), nullable=False)
    pattern: Mapped[str] = mapped_column(String(64), nullable=False)
    quorum_count: Mapped[int] = mapped_column(Integer, nullable=False)
    epsilon_spent: Mapped[float] = mapped_column(Float, nullable=False)
    delta_target: Mapped[float] = mapped_column(Float, nullable=False)
    aggregated_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class E2EEKeyEnvelope(Base):
    """Per-user / owner Shamir E2EE wrapped key envelope (zero plaintext key custody)."""

    __tablename__ = "e2ee_key_envelopes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    key_kind: Mapped[str] = mapped_column(String(32), nullable=False)  # device_backup | shamir_share
    public_key_b64: Mapped[str] = mapped_column(Text, nullable=False)
    wrapped_envelope_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
