"""AWS S3 & MinIO Tiered Archival Storage Engine."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.utils.security import decrypt_with_device_keys

logger = logging.getLogger("sentinel.storage.s3_archiver")

_BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_MAX_PRESIGN_EXPIRES_S = 604800


def _hash_file_streaming(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


class S3SigV4Signer:
    """Pure Python AWS Signature Version 4 signer for S3 & MinIO REST endpoints."""

    def __init__(
        self,
        access_key_id: str,
        secret_access_key: str,
        region: str = "us-east-1",
        service: str = "s3",
    ) -> None:
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.region = region
        self.service = service

    def _sign(self, key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def _get_signature_key(self, date_stamp: str) -> bytes:
        k_date = self._sign(("AWS4" + self.secret_access_key).encode("utf-8"), date_stamp)
        k_region = self._sign(k_date, self.region)
        k_service = self._sign(k_region, self.service)
        return self._sign(k_service, "aws4_request")

    def generate_presigned_url(
        self,
        endpoint_url: str,
        bucket: str,
        key: str,
        expires_seconds: int = 3600,
        now: datetime.datetime | None = None,
        method: str = "GET",
    ) -> str:
        """Generate a signed presigned URL for S3/MinIO access (GET or HEAD)."""
        http_method = method.strip().upper() or "GET"
        if not bucket or ".." in bucket or not _BUCKET_NAME_RE.match(bucket):
            raise ValueError(f"Invalid S3 bucket name: {bucket!r}")
        if now is None:
            now = datetime.datetime.now(datetime.timezone.utc)

        clamped_expires = max(1, min(_MAX_PRESIGN_EXPIRES_S, int(expires_seconds)))
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        parsed = urlsplit(endpoint_url.strip())
        base_scheme = parsed.scheme.lower()
        if base_scheme != "https":
            raise ValueError("S3 presigned endpoint_url must use https://")
        host = parsed.netloc
        base_path = parsed.path.rstrip("/")
        credential_scope = f"{date_stamp}/{self.region}/{self.service}/aws4_request"
        quoted_key = "/".join(
            quote(segment, safe="-_.~")
            for segment in key.lstrip("/").split("/")
        )
        canonical_uri = f"{base_path}/{bucket}/{quoted_key}"

        canonical_querystring = urlencode(
            [
                ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
                ("X-Amz-Credential", f"{self.access_key_id}/{credential_scope}"),
                ("X-Amz-Date", amz_date),
                ("X-Amz-Expires", str(clamped_expires)),
                ("X-Amz-SignedHeaders", "host"),
            ]
        )

        canonical_headers = f"host:{host}\n"
        signed_headers = "host"
        payload_hash = "UNSIGNED-PAYLOAD"

        canonical_request = (
            f"{http_method}\n{canonical_uri}\n{canonical_querystring}\n"
            f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )

        string_to_sign = (
            f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )

        signing_key = self._get_signature_key(date_stamp)
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        return f"{base_scheme}://{host}{canonical_uri}?{canonical_querystring}&X-Amz-Signature={signature}"


class S3ArchivalEngine:
    """Manages tiered clip archival, cloud offloading, and storage space reclamation."""

    async def get_or_create_config(self, db: AsyncSession, tenant_id: int) -> S3ArchiveConfig:
        res = await db.execute(
            select(S3ArchiveConfig).where(S3ArchiveConfig.tenant_id == tenant_id)
        )
        config = res.scalar_one_or_none()
        if not config:
            config = S3ArchiveConfig(
                tenant_id=tenant_id,
                endpoint_url="https://s3.amazonaws.com",
                bucket_name="sentinel-archive",
                region_name="us-east-1",
                access_key_id="",
                secret_access_key_enc="",
                storage_class="STANDARD",
                retention_local_days=7,
                retention_cloud_days=90,
                auto_offload_enabled=False,
                delete_local_after_upload=False,
            )
            db.add(config)
            await db.commit()
            await db.refresh(config)
        return config

    async def record_archived_clip(
        self,
        db: AsyncSession,
        tenant_id: int,
        clip_path: Path,
        s3_key: str | None = None,
        *,
        clips_dir: str | None = None,
    ) -> ArchivedClipMetadata:
        """Register an uploaded clip in database metadata with calculated SHA-256 integrity hash."""
        config = await self.get_or_create_config(db, tenant_id)
        if clip_path.is_symlink():
            raise ValueError("Refusing to archive symlink clip path")
        resolved_clip = clip_path.resolve()
        if clips_dir is not None:
            tenant_root = (Path(clips_dir) / str(tenant_id)).resolve()
            if resolved_clip == tenant_root or not resolved_clip.is_relative_to(tenant_root):
                raise ValueError("Clip path escapes tenant clips directory")

        is_available = resolved_clip.is_file()
        if is_available:
            sha256_hash, size_bytes = await asyncio.to_thread(
                _hash_file_streaming, resolved_clip
            )
        else:
            sha256_hash, size_bytes = "0" * 64, 0
        key = s3_key or f"tenant_{tenant_id}/{clip_path.name}"

        meta = ArchivedClipMetadata(
            tenant_id=tenant_id,
            clip_filename=clip_path.name,
            s3_bucket=config.bucket_name,
            s3_key=key,
            file_size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            is_local_available=is_available,
            local_path=str(resolved_clip) if is_available else None,
        )
        db.add(meta)
        await db.commit()
        await db.refresh(meta)
        return meta

    @staticmethod
    def resolve_secret_access_key(raw_value: str) -> str:
        """Decrypt Fernet-encrypted secret access keys cleanly before signing requests."""
        if not raw_value:
            return ""
        if raw_value.startswith("gAAAA"):
            try:
                plain = decrypt_with_device_keys(raw_value)
            except (InvalidToken, ValueError) as exc:
                raise RuntimeError("Stored S3 secret access key could not be decrypted") from exc
            if not plain or plain == raw_value:
                raise RuntimeError("Stored S3 secret access key could not be decrypted")
            return plain
        if load_config().environment == "production":
            raise RuntimeError("Refusing to use unencrypted S3 secret access key in production")
        return raw_value

    def generate_streaming_url(
        self, config: S3ArchiveConfig, metadata: ArchivedClipMetadata, expires_seconds: int = 3600
    ) -> str:
        """Generate presigned S3 URL for metadata clip."""
        signer = S3SigV4Signer(
            access_key_id=config.access_key_id,
            secret_access_key=self.resolve_secret_access_key(config.secret_access_key_enc),
            region=config.region_name,
        )
        return signer.generate_presigned_url(
            endpoint_url=config.endpoint_url,
            bucket=metadata.s3_bucket,
            key=metadata.s3_key,
            expires_seconds=expires_seconds,
        )

    async def reclaim_local_storage(
        self,
        db: AsyncSession,
        tenant_id: int,
        older_than_days: int = 7,
        *,
        clips_dir: str,
        action_request_id: int | None = None,
        process_outbox: bool = False,
    ) -> list[str] | dict[str, Any]:
        """Remove local copies of archived clips via the durable cleanup outbox.

        Only files inside this tenant's clip directory are touched, never
        incident-linked or escalated evidence, and never younger than the
        7-day retention floor. Does not commit; the caller owns the transaction.

        When ``process_outbox=False``, enqueues ``CleanupOutboxItem`` rows inside
        the active transaction without deleting any files pre-commit and returns
        a summary dict with ``media_cleanup_deferred=True`` and queued item count.
        """
        from sentinel.footage.policy import RETENTION_MIN_DAYS  # noqa: PLC0415
        from sentinel.footage.protection import protected_evidence_paths  # noqa: PLC0415
        from sentinel.storage.cleanup_outbox import (  # noqa: PLC0415
            STATUS_COMPLETED,
            enqueue_cleanup_items,
            process_cleanup_outbox,
        )

        older_than_days = max(older_than_days, RETENTION_MIN_DAYS)
        clips_root = Path(clips_dir).resolve()
        tenant_root = (clips_root / str(tenant_id)).resolve()
        protected = {
            (
                Path(value).resolve()
                if Path(value).is_absolute()
                else (clips_root / value).resolve()
            )
            for value in await protected_evidence_paths(db, tenant_id)
        }
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=older_than_days)

        res = await db.execute(
            select(ArchivedClipMetadata).where(
                ArchivedClipMetadata.tenant_id == tenant_id,
                ArchivedClipMetadata.uploaded_at <= cutoff,
                ArchivedClipMetadata.is_local_available == True,  # noqa: E712
            )
        )
        clips = res.scalars().all()
        reclaimed: list[str] = []
        pending_clips: list[ArchivedClipMetadata] = []
        outbox_payloads: list[dict[str, object]] = []

        for clip in clips:
            if not clip.local_path:
                continue
            p = Path(clip.local_path)
            resolved = p.resolve()
            if p.is_symlink() or not resolved.is_relative_to(tenant_root):
                logger.warning("Refusing to reclaim clip outside tenant storage: %s", p.name)
                continue
            if resolved in protected:
                continue
            if resolved.is_file():
                pending_clips.append(clip)
                outbox_payloads.append(
                    {
                        "media_kind": "clip",
                        "target_ref": str(resolved),
                        "payload_json": {
                            "clips_dir": clips_dir,
                            "clip_filename": clip.clip_filename,
                            "metadata_id": clip.id,
                        },
                    }
                )
            else:
                clip.is_local_available = False
                clip.local_path = None

        enqueued = []
        if outbox_payloads:
            enqueued = await enqueue_cleanup_items(
                db,
                tenant_id=tenant_id,
                items=outbox_payloads,
                action_request_id=action_request_id,
            )
            if not process_outbox:
                await db.flush()
                return {
                    "media_cleanup_deferred": True,
                    "queued_count": len(enqueued),
                    "queued_files": [clip.clip_filename for clip in pending_clips],
                    "enqueued_item_ids": [row.id for row in enqueued],
                }
            await process_cleanup_outbox(
                db,
                item_ids=[row.id for row in enqueued],
                limit=max(100, len(enqueued) + 10),
            )
            for clip, outbox_row in zip(pending_clips, enqueued, strict=True):
                if outbox_row.status == STATUS_COMPLETED:
                    reclaimed.append(clip.clip_filename)
                    clip.is_local_available = False
                    clip.local_path = None
                else:
                    logger.warning(
                        "Local clip %s cleanup deferred to outbox retry (status=%s): %s",
                        clip.clip_filename,
                        outbox_row.status,
                        outbox_row.last_error,
                    )

        await db.flush()
        if not process_outbox:
            return {
                "media_cleanup_deferred": True,
                "queued_count": 0,
                "queued_files": [],
                "enqueued_item_ids": [],
            }
        return reclaimed


global_s3_archiver = S3ArchivalEngine()
