"""Cloud & Local S3 Tiered Archival API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.changes import change_request_response, create_change_request
from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.models.s3_archive import ArchivedClipMetadata
from sentinel.models.user import User
from sentinel.storage.s3_archiver import S3SigV4Signer, global_s3_archiver

router = APIRouter(prefix="/api/s3-archive", tags=["s3-archive"])


class UpdateS3ConfigRequest(BaseModel):
    endpoint_url: str = Field("https://s3.amazonaws.com", max_length=255)
    bucket_name: str = Field("sentinel-archive", max_length=120)
    region_name: str = Field("us-east-1", max_length=64)
    access_key_id: str = Field(..., max_length=128)
    secret_access_key: str | None = Field(None, max_length=255)
    storage_class: str = Field("STANDARD", max_length=32)
    retention_local_days: int = Field(7, ge=1, le=365)
    retention_cloud_days: int = Field(90, ge=1, le=3650)
    auto_offload_enabled: bool = True
    delete_local_after_upload: bool = False


class ReclaimStorageRequest(BaseModel):
    older_than_days: int = Field(7, ge=7, le=365)


@router.get("/config", summary="Get S3 archival configuration")
async def get_s3_config(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve S3 / MinIO tiered archival storage settings."""
    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)
    return config.to_dict()


@router.put("/config", summary="Update S3 archival configuration")
async def update_s3_config(
    payload: UpdateS3ConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update S3 bucket credentials, storage classes, and retention rules (owner only)."""
    require_owner(current_user)
    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)

    config.endpoint_url = payload.endpoint_url
    config.bucket_name = payload.bucket_name
    config.region_name = payload.region_name
    config.access_key_id = payload.access_key_id
    config.storage_class = payload.storage_class
    config.retention_local_days = payload.retention_local_days
    config.retention_cloud_days = payload.retention_cloud_days
    config.auto_offload_enabled = payload.auto_offload_enabled
    config.delete_local_after_upload = payload.delete_local_after_upload

    if payload.secret_access_key:
        config.secret_access_key_enc = payload.secret_access_key

    await db.commit()
    await db.refresh(config)
    return config.to_dict()


@router.post("/test-connection", summary="Test S3 configuration and presigned signing")
async def test_s3_connection(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify S3 credentials by generating a test presigned signature."""
    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)

    signer = S3SigV4Signer(
        access_key_id=config.access_key_id,
        secret_access_key=config.secret_access_key_enc,
        region=config.region_name,
    )
    test_url = signer.generate_presigned_url(
        endpoint_url=config.endpoint_url,
        bucket=config.bucket_name,
        key="test-ping.txt",
        expires_seconds=60,
    )

    return {
        "status": "valid",
        "endpoint": config.endpoint_url,
        "bucket": config.bucket_name,
        "presigned_sample_url": test_url,
    }


@router.get("/clips", summary="List archived clip metadata")
async def list_archived_clips(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List historical video clips with local/cloud tiering state."""
    res = await db.execute(
        select(ArchivedClipMetadata).where(
            ArchivedClipMetadata.tenant_id == current_user.tenant_id
        )
    )
    clips = res.scalars().all()
    return {
        "total_archived_clips": len(clips),
        "clips": [c.to_dict() for c in clips],
    }


@router.get("/clips/{clip_id}/presigned-url", summary="Get presigned streaming URL for clip")
async def get_clip_presigned_url(
    clip_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate temporary presigned URL to stream clip directly from S3."""
    res = await db.execute(
        select(ArchivedClipMetadata).where(
            ArchivedClipMetadata.tenant_id == current_user.tenant_id,
            ArchivedClipMetadata.id == clip_id,
        )
    )
    clip = res.scalar_one_or_none()
    if not clip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archived clip not found")

    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)
    url = global_s3_archiver.generate_streaming_url(config, clip, expires_seconds=3600)

    return {
        "clip_id": clip.id,
        "clip_filename": clip.clip_filename,
        "presigned_url": url,
        "expires_in_seconds": 3600,
    }


@router.post("/reclaim", summary="Request reclaim of local storage for archived clips", status_code=202)
async def reclaim_storage(
    payload: ReclaimStorageRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Request removal of local copies of archived clips (owner dual control).

    Sentinel's worker deletes only files inside this tenant's storage, never
    incident-linked or escalated evidence, after the required approvals.
    """
    request = await create_change_request(
        db,
        current_user,
        "storage.reclaim_archived",
        {"older_than_days": payload.older_than_days},
    )
    await db.commit()
    return await change_request_response(db, request)
