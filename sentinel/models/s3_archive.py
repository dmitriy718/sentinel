"""Cloud & Local S3 Tiered Archival database models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class S3ArchiveConfig(Base):
    """Configuration for AWS S3 / MinIO tiered archival storage."""

    __tablename__ = "s3_archive_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, unique=True, index=True
    )
    endpoint_url: Mapped[str] = mapped_column(
        String(255), default="https://s3.amazonaws.com", nullable=False
    )
    bucket_name: Mapped[str] = mapped_column(String(120), default="sentinel-archive", nullable=False)
    region_name: Mapped[str] = mapped_column(String(64), default="us-east-1", nullable=False)
    access_key_id: Mapped[str] = mapped_column(String(128), default="MOCK_ACCESS_KEY", nullable=False)
    secret_access_key_enc: Mapped[str] = mapped_column(
        String(255), default="MOCK_SECRET_KEY", nullable=False
    )
    storage_class: Mapped[str] = mapped_column(String(32), default="STANDARD", nullable=False)
    retention_local_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    retention_cloud_days: Mapped[int] = mapped_column(Integer, default=90, nullable=False)
    auto_offload_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delete_local_after_upload: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "endpoint_url": self.endpoint_url,
            "bucket_name": self.bucket_name,
            "region_name": self.region_name,
            "access_key_id": self.access_key_id,
            "storage_class": self.storage_class,
            "retention_local_days": self.retention_local_days,
            "retention_cloud_days": self.retention_cloud_days,
            "auto_offload_enabled": self.auto_offload_enabled,
            "delete_local_after_upload": self.delete_local_after_upload,
            "created_at": self.created_at.isoformat(),
        }


class ArchivedClipMetadata(Base):
    """Metadata tracking clips offloaded to S3 / MinIO object storage."""

    __tablename__ = "archived_clips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    clip_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    s3_bucket: Mapped[str] = mapped_column(String(120), nullable=False)
    s3_key: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_local_available: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    local_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "clip_filename": self.clip_filename,
            "s3_bucket": self.s3_bucket,
            "s3_key": self.s3_key,
            "file_size_bytes": self.file_size_bytes,
            "sha256_hash": self.sha256_hash,
            "is_local_available": self.is_local_available,
            "local_path": self.local_path,
            "uploaded_at": self.uploaded_at.isoformat(),
        }
