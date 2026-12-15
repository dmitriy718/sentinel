"""Early Warning data model (migration 013, plan §6 F9).

Nothing here stores a box, a track id, an identity or an image: pattern
events keep allowlisted scalar features, plain-language signal levels and the
stage. Shadow and timeline-only events and their clips are short-lived (see
:mod:`sentinel.patterns.retention`); events that raised an Alert follow alert
retention (they are deleted with their Alert).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PatternCameraSettings(Base):
    """Owner choices for one camera. Policy may still turn things off."""

    __tablename__ = "pattern_camera_settings"
    __table_args__ = (
        CheckConstraint("sensitivity IN ('low', 'standard', 'high')", name="pattern_sensitivity_valid"),
    )

    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    shadow: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sensitivity: Mapped[str] = mapped_column(String(12), default="standard", nullable=False)
    #: catalog key -> bool (owner choice; missing keys use the policy default).
    patterns_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: {"knife": true, "scissors": false, "baseball_bat": false}
    weapon_classes_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    venue_crowd: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notice_ack_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notice_ack_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notice_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class PatternSiteSettings(Base):
    __tablename__ = "pattern_site_settings"

    site_id: Mapped[int] = mapped_column(Integer, ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    sampling_opt_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: stage -> plain-text SOP (the non-editable footer is added on read).
    sop_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sop_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class PatternDpiaDocument(Base):
    """An uploaded DPIA (PDF) for a site. The file lives outside static roots."""

    __tablename__ = "pattern_dpia_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    site_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class PatternEvent(Base):
    __tablename__ = "pattern_events"
    __table_args__ = (
        Index("ix_pattern_events_tenant_camera_created", "tenant_id", "camera_id", "created_at"),
        Index("ix_pattern_events_tenant_pattern_capture", "tenant_id", "pattern", "capture_ts"),
        CheckConstraint("score >= 0.0 AND score <= 1.0", name="pattern_event_score_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    # Events with an Alert follow alert retention: deleted with the Alert.
    alert_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("alerts.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_msg_id: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    pattern: Mapped[str] = mapped_column(String(40), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    severity: Mapped[str] = mapped_column(String(12), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    calibrated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    shadow: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delayed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    signals_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    features_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    group_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    effective_fps: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    scorer_version: Mapped[str] = mapped_column(String(40), nullable=False)
    sop_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    escalation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    e_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    conformal_p: Mapped[float | None] = mapped_column(Float, nullable=True)
    epistemic_sd: Mapped[float | None] = mapped_column(Float, nullable=True)
    capture_ts: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class PatternEventClip(Base):
    """Clip of a shadow or timeline-only event (events with an Alert use alert_clips)."""

    __tablename__ = "pattern_event_clips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pattern_events.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class PatternFeedback(Base):
    __tablename__ = "pattern_feedback"
    __table_args__ = (
        UniqueConstraint("event_id", "user_id", name="uq_pattern_feedback_event_user"),
        CheckConstraint(
            "label IN ('true_escalated', 'true_resolved', 'false_benign', 'unsure')",
            name="pattern_feedback_label_valid",
        ),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('play', 'hug', 'sport', 'staff', 'dance', 'other', "
            "'person_ok', 'assistance_given', 'exclusion_zone_missed')",
            name="pattern_feedback_reason_valid",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pattern_events.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(20), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reviewer_role: Mapped[str] = mapped_column(String(20), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class PatternFeatureSample(Base):
    """Opt-in derived scalars of sampled windows (presumed negatives), <= 30 days."""

    __tablename__ = "pattern_feature_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    camera_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pattern: Mapped[str] = mapped_column(String(40), nullable=False)
    features_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sampling_propensity: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False, index=True)


class PatternCalibration(Base):
    __tablename__ = "pattern_calibrations"
    __table_args__ = (
        Index("ix_pattern_calibrations_site_pattern", "tenant_id", "site_id", "pattern"),
        CheckConstraint(
            "status IN ('proposed', 'active', 'rolled_back', 'rejected', 'stale')",
            name="pattern_calibration_status_valid",
        ),
        CheckConstraint("kind IN ('platt', 'full')", name="pattern_calibration_kind_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    site_id: Mapped[int] = mapped_column(Integer, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    pattern: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    weights_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    hessian_diag_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    conformal_q_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    eprocess_cfg_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    bias: Mapped[float] = mapped_column(Float, nullable=False)
    scale: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    n_events: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_pos: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_neg: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    scorer_version: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="proposed")
    proposed_by: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    self_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


PATTERN_MODELS = (
    PatternCameraSettings,
    PatternSiteSettings,
    PatternDpiaDocument,
    PatternEvent,
    PatternEventClip,
    PatternFeedback,
    PatternFeatureSample,
    PatternCalibration,
)
