"""Sentinel 4.0 GPU PrivacyRedactor disclosure pack & owner-quorum escrow models."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DisclosurePack(Base):
    """FOIA/GDPR redacted evidence package paired with Hybrid Owner-Quorum raw escrow."""

    __tablename__ = "disclosure_packs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    incident_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    requested_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    legal_basis: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    redacted_archive_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    redacted_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    escrow_envelope_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    c2pa_manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
