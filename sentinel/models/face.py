"""Face recognition data model.

Biometric records (enrolled people, samples, embeddings, enrollment images, and
non-evidence match logs) are erasable. Embeddings and images are stored
encrypted (see ``sentinel.faces.crypto``). Compliance records keep proof of
consent without any biometric content. Nothing here stores embeddings of people
who were not explicitly enrolled.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


WATCHLIST_LABELS = frozenset({"banned"})


class KnownFace(Base):
    """An enrolled person. Embeddings live in ``KnownFaceSample``."""

    __tablename__ = "known_faces"
    __table_args__ = (
        # Idempotency for automatic enrollment: (camera, track, first sample ts).
        Index("uq_known_faces_enroll_key", "tenant_id", "enroll_key", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(50), nullable=False, default="employee")
    # Legacy InsightFace column, kept for additive migration only. Always b"".
    embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, default=b"")
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    alert_on_sight: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    enrollment_status: Mapped[str] = mapped_column(String(24), default="pending")
    consent_basis: Mapped[str | None] = mapped_column(String(24), nullable=True)
    consent_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    release_doc_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notice_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    collector_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    basis_reference_incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    review_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    false_match_count: Mapped[int] = mapped_column(Integer, default=0)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source: Mapped[str | None] = mapped_column(String(24), nullable=True)
    legacy_unverified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_minor: Mapped[bool] = mapped_column(Boolean, default=False)
    parental_consent: Mapped[bool] = mapped_column(Boolean, default=False)

    # Automatic enrollment on consented-population cameras. A provisional
    # identity is unverified until an owner/admin links it to a signed release.
    provisional: Mapped[bool] = mapped_column(Boolean, default=False)
    release_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("face_releases.id", ondelete="SET NULL"), nullable=True
    )
    linked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    first_enrolled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sighting_count: Mapped[int] = mapped_column(Integer, default=0)
    enroll_key: Mapped[str | None] = mapped_column(String(96), nullable=True)
    source_camera_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pad_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    @property
    def is_watchlist(self) -> bool:
        return self.label in WATCHLIST_LABELS or bool(self.alert_on_sight)


class KnownFaceSample(Base):
    """One enrollment photo and its encrypted embedding (pending until processed)."""

    __tablename__ = "known_face_samples"
    __table_args__ = (Index("ix_known_face_samples_status", "status", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    known_face_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("known_faces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    failure_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    encrypted_embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(32), nullable=True)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False, default=128)
    encryption_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v1")
    quality: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class FaceRecognitionLog(Base):
    """A match against an enrolled person (unknown faces are not logged by default)."""

    __tablename__ = "face_recognition_log"
    __table_args__ = (
        Index(
            "ix_face_recognition_log_tenant_face_created",
            "tenant_id",
            "known_face_id",
            "created_at",
        ),
        Index(
            "ix_face_recognition_log_tenant_camera_created",
            "tenant_id",
            "camera_id",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    known_face_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("known_faces.id", ondelete="SET NULL"), nullable=True
    )
    matched_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    matched_label: Mapped[str | None] = mapped_column(String(50), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    bbox: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_recognized: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)

    source_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    alert_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True
    )
    crop_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    similarity_band: Mapped[str | None] = mapped_column(String(12), nullable=True)
    verify_outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    verified_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False)


class FaceSettings(Base):
    """Per-tenant face recognition settings and onboarding state."""

    __tablename__ = "face_settings"

    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), primary_key=True)
    onboarding_state: Mapped[str] = mapped_column(String(24), default="not_started")
    acknowledged_policy_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acknowledged_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    recognized_threshold: Mapped[float] = mapped_column(Float, default=0.42)
    watchlist_threshold: Mapped[float] = mapped_column(Float, default=0.50)
    unknown_logging: Mapped[bool] = mapped_column(Boolean, default=False)
    log_retention_days: Mapped[int] = mapped_column(Integer, default=30)
    log_employee_matches: Mapped[bool] = mapped_column(Boolean, default=False)
    external_crop_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    gallery_version: Mapped[int] = mapped_column(Integer, default=1)
    gallery_cap: Mapped[int] = mapped_column(Integer, default=500)
    watchlist_cap: Mapped[int] = mapped_column(Integer, default=100)
    attestations: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Identify-and-store at consented sites (dual control to enable, immediate off).
    auto_enroll_consented: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_enroll_attestation_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    auto_enroll_enabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_enroll_daily_cap: Mapped[int] = mapped_column(Integer, default=50)
    auto_enroll_paused_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Nullable auto-enrollment quality overrides (None = built-in defaults in sentinel.faces.matching).
    auto_enroll_min_iod: Mapped[float | None] = mapped_column(Float, nullable=True)
    auto_enroll_max_yaw: Mapped[float | None] = mapped_column(Float, nullable=True)
    auto_enroll_min_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Shown on the People page: a recently erased person may reappear as provisional.
    last_erasure_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Active embedding model & explicit reversible gallery migration state (Migration 025).
    active_embedding_model: Mapped[str] = mapped_column(String(32), nullable=False, default="sface-2021dec")
    migration_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Presentation-attack detection (PAD) policy settings (Migration 026).
    pad_policy: Mapped[str | None] = mapped_column(String(16), nullable=True, default="required")
    pad_ir_policy: Mapped[str | None] = mapped_column(String(24), nullable=True, default="abstain_block")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class Site(Base):
    """A physical location. Jurisdiction rules are evaluated per site."""

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    region: Mapped[str | None] = mapped_column(String(8), nullable=True)
    city: Mapped[str | None] = mapped_column(String(64), nullable=True)
    site_type: Mapped[str] = mapped_column(String(24), default="other")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class FaceComplianceRecord(Base):
    """Proof of consent kept after erasure (no image, no embedding)."""

    __tablename__ = "face_compliance_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    subject_ref: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    consent_basis: Mapped[str | None] = mapped_column(String(24), nullable=True)
    consent_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    release_doc_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    release_doc_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notice_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    erased_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    retain_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class FaceSubjectRequest(Base):
    """Access, erasure, or contest request from a member of the public."""

    __tablename__ = "face_subject_requests"
    __table_args__ = (UniqueConstraint("tenant_id", "reference", name="uq_face_subject_request_ref"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    reference: Mapped[str] = mapped_column(String(24), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # access | erasure | contest
    known_face_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subject_ref: Mapped[str | None] = mapped_column(String(32), nullable=True)
    identity_verified_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    identity_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")
    due_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class FaceRelease(Base):
    """A signed biometric release on the site roster (no image, no template)."""

    __tablename__ = "face_releases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    signer_name: Mapped[str] = mapped_column(String(100), nullable=False)
    signed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    term_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    release_doc_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    release_doc_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    covers_auto_enrollment: Mapped[bool] = mapped_column(Boolean, default=True)
    covers_suppression: Mapped[bool] = mapped_column(Boolean, default=False)
    is_minor: Mapped[bool] = mapped_column(Boolean, default=False)
    parental_release: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class FaceSuppressionTemplate(Base):
    """Nameless "do not re-enroll" template, kept only under a written release."""

    __tablename__ = "face_suppression_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    release_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("face_releases.id", ondelete="CASCADE"), nullable=False
    )
    encrypted_embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False, default=128)
    encryption_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v1")
    retain_until: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
