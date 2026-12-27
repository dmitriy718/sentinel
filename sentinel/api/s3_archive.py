"""Cloud & Local S3 Tiered Archival API Router."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
import httpx
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.contracts import OperationResult
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_strict_owner,
)
from sentinel.config import load_config
from sentinel.footage.actions import HANDLERS, _coverage
from sentinel.footage.changes import change_request_response, create_change_request
from sentinel.footage.coverage import COVERAGE_OPS, CoverageOp, gate_coverage_change
from sentinel.footage.policy import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS, require_footage_owner
from sentinel.middleware.rate_limit import enforce_rate_limit
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.models.user import User
from sentinel.storage.s3_archiver import S3SigV4Signer, global_s3_archiver
from sentinel.utils.audit import log_audit
from sentinel.utils.network import (
    UnsafeURL,
    create_safe_public_async_client,
    pop_validated_ips,
    validate_public_webhook_destination,
    validate_webhook_url_syntax,
)
from sentinel.utils.security import decrypt_value, decrypt_with_device_keys, encrypt_value, get_device_key
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select

COVERAGE_OPS.setdefault(
    "s3.update_config",
    CoverageOp(
        "sentinel.api.s3_archive",
        "update_s3_config",
        "UpdateS3ConfigRequest",
        body_param="payload",
        user_param="current_user",
        session_param="db",
    ),
)
HANDLERS.setdefault("s3.update_config", _coverage)

router = APIRouter(prefix="/api/s3-archive", tags=["s3-archive"])

_PLACEHOLDER_SECRETS = frozenset({"", "MOCK_SECRET_KEY", "DEMO_SECRET"})
_PLACEHOLDER_ACCESS_KEYS = frozenset({"MOCK_ACCESS_KEY", "DEMO_KEY"})
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_S3_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")


def _encrypt_s3_secret(secret_value: str) -> str:
    """Encrypt an S3 secret access key at rest; avoid double-encryption on coverage replay."""
    key = get_device_key()
    if secret_value.startswith("gAAAA"):
        try:
            decrypt_value(secret_value, key)
            return secret_value
        except (InvalidToken, ValueError):
            pass
    return encrypt_value(secret_value, key)


def _resolve_s3_secret_optional(config: S3ArchiveConfig) -> str | None:
    raw = (config.secret_access_key_enc or "").strip()
    if raw in _PLACEHOLDER_SECRETS:
        return None
    try:
        plain = decrypt_with_device_keys(raw)
        return None if plain in _PLACEHOLDER_SECRETS else plain
    except Exception:
        if raw.startswith("gAAAA") or load_config().environment == "production":
            return None
        return raw


def _resolve_s3_secret(config: S3ArchiveConfig) -> str:
    plain = _resolve_s3_secret_optional(config)
    if not plain or not config.access_key_id or config.access_key_id in _PLACEHOLDER_ACCESS_KEYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="S3 credentials are not configured",
        )
    return plain


async def _validate_s3_endpoint_url(url: str) -> str:
    try:
        validate_webhook_url_syntax(url)
    except UnsafeURL as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    try:
        await validate_public_webhook_destination(url)
    except UnsafeURL as exc:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if (
            str(exc) == "Webhook hostname could not be resolved"
            and load_config().environment != "production"
            and parsed.scheme.lower() == "https"
            and host.endswith((".internal", ".local", ".test"))
        ):
            return url
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return url


def _sanitize_s3_config_dict(config: S3ArchiveConfig) -> dict[str, Any]:
    data = config.to_dict()
    if data.get("access_key_id") in _PLACEHOLDER_ACCESS_KEYS:
        data["access_key_id"] = ""
    data["has_secret_access_key"] = _resolve_s3_secret_optional(config) is not None
    return data


class UpdateS3ConfigRequest(BaseModel):
    endpoint_url: str = Field("https://s3.amazonaws.com", max_length=255)
    bucket_name: str = Field("sentinel-archive", max_length=120)
    region_name: str = Field("us-east-1", max_length=64)
    access_key_id: str = Field(..., min_length=1, max_length=128)
    secret_access_key: str | None = Field(None, max_length=255)
    storage_class: str = Field("STANDARD", max_length=32)
    retention_local_days: int = Field(
        RETENTION_MIN_DAYS, ge=RETENTION_MIN_DAYS, le=RETENTION_MAX_DAYS
    )
    retention_cloud_days: int = Field(90, ge=RETENTION_MIN_DAYS, le=3650)
    auto_offload_enabled: bool = True
    delete_local_after_upload: bool = False

    @field_validator("bucket_name")
    @classmethod
    def validate_bucket_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _S3_BUCKET_RE.fullmatch(cleaned) or ".." in cleaned:
            raise ValueError("Invalid S3 bucket_name format")
        return cleaned

    @field_validator("region_name")
    @classmethod
    def validate_region_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _S3_REGION_RE.fullmatch(cleaned):
            raise ValueError("Invalid S3 region_name format")
        return cleaned

    @field_validator("secret_access_key")
    @classmethod
    def validate_secret_length(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("gAAAA") and len(value) > 128:
            raise ValueError("secret_access_key must be at most 128 characters")
        return value


class ReclaimStorageRequest(BaseModel):
    older_than_days: int = Field(7, ge=7, le=365)


class TestS3ConnectionRequest(BaseModel):
    probe: bool = False


@router.get("/config", summary="Get S3 archival configuration")
async def get_s3_config(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve S3 / MinIO tiered archival storage settings (owner/admin only)."""
    require_owner_or_admin(current_user)
    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)
    if config.secret_access_key_enc in _PLACEHOLDER_SECRETS and config.secret_access_key_enc != "":
        config.secret_access_key_enc = ""
        if config.access_key_id in _PLACEHOLDER_ACCESS_KEYS:
            config.access_key_id = ""
        await db.commit()
        await db.refresh(config)
    return _sanitize_s3_config_dict(config)


@router.put("/config", summary="Update S3 archival configuration", response_model=None)
async def update_s3_config(
    payload: UpdateS3ConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any] | Response:
    """Update S3 bucket credentials, storage classes, and retention rules."""
    require_footage_owner(current_user)
    require_strict_owner(current_user)
    if payload.access_key_id in _PLACEHOLDER_ACCESS_KEYS or (
        payload.secret_access_key is not None
        and payload.secret_access_key.strip() in _PLACEHOLDER_SECRETS
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Placeholder S3 credentials are not permitted",
        )
    await _validate_s3_endpoint_url(payload.endpoint_url)

    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)

    enabling_delete_local = (
        payload.delete_local_after_upload and not config.delete_local_after_upload
    )
    decreasing_retention = (
        payload.retention_local_days < config.retention_local_days
        or payload.retention_cloud_days < config.retention_cloud_days
    )
    has_active_remote = bool(
        config.access_key_id
        and config.access_key_id not in _PLACEHOLDER_ACCESS_KEYS
        and _resolve_s3_secret_optional(config) is not None
    )
    redirecting_active_bucket = has_active_remote and (
        payload.endpoint_url != config.endpoint_url
        or payload.bucket_name != config.bucket_name
    )

    encrypted_secret: str | None = None
    if payload.secret_access_key:
        encrypted_secret = _encrypt_s3_secret(payload.secret_access_key)

    if enabling_delete_local or decreasing_retention or redirecting_active_bucket:
        safe_payload = (
            payload.model_copy(update={"secret_access_key": encrypted_secret})
            if encrypted_secret is not None
            else payload
        )
        gated = await gate_coverage_change(
            db,
            current_user,
            "s3.update_config",
            target={},
            body=safe_payload,
            summary=f"Update S3 archival policy/target for bucket {payload.bucket_name}",
        )
        if gated is not None:
            return gated

    config.endpoint_url = payload.endpoint_url
    config.bucket_name = payload.bucket_name
    config.region_name = payload.region_name
    config.access_key_id = payload.access_key_id
    config.storage_class = payload.storage_class
    config.retention_local_days = payload.retention_local_days
    config.retention_cloud_days = payload.retention_cloud_days
    config.auto_offload_enabled = payload.auto_offload_enabled
    config.delete_local_after_upload = payload.delete_local_after_upload

    if encrypted_secret is not None:
        config.secret_access_key_enc = encrypted_secret
    elif config.secret_access_key_enc in _PLACEHOLDER_SECRETS:
        config.secret_access_key_enc = ""

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="s3_archive.update_config",
        resource_type="s3_archive_config",
        resource_id=str(config.id),
        details={
            "endpoint_url": payload.endpoint_url,
            "bucket_name": payload.bucket_name,
            "delete_local_after_upload": payload.delete_local_after_upload,
        },
    )
    await db.commit()
    await db.refresh(config)
    return _sanitize_s3_config_dict(config)


@router.post("/test-connection", summary="Test S3 configuration and optional live connectivity probe")
async def test_s3_connection(
    request: Request,
    probe: bool = Query(
        False,
        description="Execute a bounded live HTTP HEAD probe against the presigned S3 URL",
    ),
    payload: TestS3ConnectionRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify S3 credentials via local SigV4 signing or an optional bounded live HEAD probe."""
    require_owner_or_admin(current_user)
    await enforce_rate_limit(
        request,
        identity=f"tenant:{current_user.tenant_id}:user:{current_user.id}",
        group_override="s3_archive:test",
        limit_override=(10, 60),
    )
    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)
    await _validate_s3_endpoint_url(config.endpoint_url)
    pinned_ips = pop_validated_ips(config.endpoint_url)
    secret_access_key = _resolve_s3_secret(config)
    should_probe = bool(probe or (payload.probe if payload is not None else False))

    signer = S3SigV4Signer(
        access_key_id=config.access_key_id,
        secret_access_key=secret_access_key,
        region=config.region_name,
    )
    test_url = signer.generate_presigned_url(
        endpoint_url=config.endpoint_url,
        bucket=config.bucket_name,
        key="test-ping.txt",
        expires_seconds=60,
        method="HEAD" if should_probe else "GET",
    )

    if not should_probe:
        result = OperationResult(
            status="signed_only_not_probed",
            message=(
                "Presigned S3 URL generated locally; no live connectivity probe was executed"
            ),
            resource_type="s3_archive_config",
            resource_id=str(config.id),
            verified=False,
            details={
                "endpoint": config.endpoint_url,
                "bucket": config.bucket_name,
                "probed": False,
            },
        )
        return {
            **result.model_dump(),
            "endpoint": config.endpoint_url,
            "bucket": config.bucket_name,
            "presigned_sample_url": test_url,
        }

    try:
        async with create_safe_public_async_client(
            timeout=5.0,
            allow_http=urlsplit(config.endpoint_url).scheme.lower() == "http",
            reject_redirects=True,
            pinned_ips=pinned_ips,
            client_cls=httpx.AsyncClient,
        ) as client:
            resp = await client.head(test_url)
    except UnsafeURL as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except (httpx.HTTPError, OSError) as exc:
        result = OperationResult(
            status="failed",
            message=f"S3 live connectivity probe failed: {type(exc).__name__}",
            resource_type="s3_archive_config",
            resource_id=str(config.id),
            verified=False,
            details={
                "endpoint": config.endpoint_url,
                "bucket": config.bucket_name,
                "probed": True,
                "error_type": type(exc).__name__,
            },
        )
        return {
            **result.model_dump(),
            "endpoint": config.endpoint_url,
            "bucket": config.bucket_name,
            "presigned_sample_url": test_url,
        }

    reachable = (200 <= resp.status_code < 300) or resp.status_code == 404
    if reachable:
        result = OperationResult(
            status="completed",
            message=(
                "S3 endpoint responded to signed HEAD probe (bucket reachable)"
                if resp.status_code == 404
                else "S3 endpoint responded successfully to signed HEAD probe"
            ),
            resource_type="s3_archive_config",
            resource_id=str(config.id),
            verified=True,
            details={
                "endpoint": config.endpoint_url,
                "bucket": config.bucket_name,
                "probed": True,
                "http_status": resp.status_code,
            },
        )
    else:
        result = OperationResult(
            status="failed",
            message=f"S3 signed HEAD probe rejected with HTTP {resp.status_code}",
            resource_type="s3_archive_config",
            resource_id=str(config.id),
            verified=False,
            details={
                "endpoint": config.endpoint_url,
                "bucket": config.bucket_name,
                "probed": True,
                "http_status": resp.status_code,
            },
        )

    return {
        **result.model_dump(),
        "endpoint": config.endpoint_url,
        "bucket": config.bucket_name,
        "presigned_sample_url": test_url,
    }


@router.get("/clips", summary="List archived clip metadata")
async def list_archived_clips(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List historical video clips with local/cloud tiering state."""
    res = await db.execute(
        tenant_select(ArchivedClipMetadata, current_user.tenant_id)
        .order_by(ArchivedClipMetadata.id.desc())
        .limit(limit)
    )
    clips = res.scalars().all()
    is_owner = current_user.role == "owner" and not current_user.is_platform_admin
    items: list[dict[str, Any]] = []
    for c in clips:
        d = c.to_dict()
        if not is_owner and d.get("local_path"):
            d["local_path"] = Path(str(d["local_path"])).name
        items.append(d)
    return {
        "total_archived_clips": len(items),
        "clips": items,
    }


@router.get("/clips/{clip_id}/presigned-url", summary="Get presigned streaming URL for clip")
async def get_clip_presigned_url(
    clip_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate temporary presigned URL to stream clip directly from S3."""
    clip = await get_tenant_entity(
        db, ArchivedClipMetadata, clip_id, current_user.tenant_id
    )
    if not clip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archived clip not found")

    config = await global_s3_archiver.get_or_create_config(db, current_user.tenant_id)
    secret_access_key = _resolve_s3_secret(config)
    signer = S3SigV4Signer(
        access_key_id=config.access_key_id,
        secret_access_key=secret_access_key,
        region=config.region_name,
    )
    url = signer.generate_presigned_url(
        endpoint_url=config.endpoint_url,
        bucket=clip.s3_bucket,
        key=clip.s3_key,
        expires_seconds=3600,
    )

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
