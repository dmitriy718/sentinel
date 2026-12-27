"""Sentinel 4.0 fleet OTA, DP-FedAvg calibration, and E2EE key-envelope models."""

from __future__ import annotations

from datetime import datetime, timezone
import secrets
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _default_round_nonce() -> str:
    return secrets.token_hex(16)


class FleetOTABundle(Base):
    """Signed TUF-style OTA bundle state anchored by monotonic anti-rollback sequence."""

    __tablename__ = "fleet_ota_bundles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "bundle_id", name="uq_fleet_ota_bundles_tenant_bundle"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    bundle_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ota_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    target_version: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_b64: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="manifest_staged")
    change_request_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("footage_change_requests.id", ondelete="SET NULL"), nullable=True
    )
    artifact_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifact_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    artifact_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    staged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    health_gate_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class OTAAntiRollbackState(Base):
    """Durable per-tenant monotonic OTA anti-rollback watermark and active slot pointers.

    Stored independently of ``fleet_ota_bundles`` so pruning historical bundle rows
    can never allow a sequence downgrade or replay.
    """

    __tablename__ = "ota_anti_rollback_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, unique=True, index=True
    )
    highest_verified_sequence: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    active_sequence: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    active_bundle_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_bundle_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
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


class DPPrivacyAccountant(Base):
    """Durable per-tenant differential-privacy budget ledger & round nonce state."""

    __tablename__ = "dp_privacy_accountants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, unique=True, index=True
    )
    max_epsilon_budget: Mapped[float] = mapped_column(Float, nullable=False, default=10.0)
    cumulative_epsilon: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    delta_target: Mapped[float] = mapped_column(Float, nullable=False, default=1e-5)
    round_counter: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active_round_nonce: Mapped[str] = mapped_column(
        String(64), nullable=False, default=_default_round_nonce
    )
    used_nonces_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class FederatedSiteKey(Base):
    """Tenant-enrolled Ed25519 public key authenticating a participating federated site."""

    __tablename__ = "federated_site_keys"
    __table_args__ = (
        UniqueConstraint("tenant_id", "site_id", name="uq_federated_site_keys_tenant_site"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    site_id: Mapped[str] = mapped_column(String(128), nullable=False)
    public_key_pem: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enrolled_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DPFederatedRoundParticipant(Base):
    """Per-round cryptographic participant receipt preventing duplicate sites in a quorum."""

    __tablename__ = "dp_federated_round_participants"
    __table_args__ = (
        UniqueConstraint(
            "round_id", "site_id", name="uq_dp_federated_round_participants_round_site"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    round_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dp_federated_rounds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    site_id: Mapped[str] = mapped_column(String(128), nullable=False)
    signature_b64: Mapped[str] = mapped_column(Text, nullable=False)
    round_nonce: Mapped[str] = mapped_column(String(64), nullable=False)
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
