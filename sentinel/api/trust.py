"""Hardware Root of Trust & Evidence Signing API Router."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User
from sentinel.security.hardware_rot import (
    global_evidence_signer,
    global_hardware_rot,
)

router = APIRouter(prefix="/api/trust", tags=["trust"])


class VerifyEvidenceRequest(BaseModel):
    manifest: dict[str, Any] = Field(..., description="Complete evidence manifest JSON")
    payload_base64: str | None = Field(None, description="Optional Base64 encoded payload to verify hash against manifest")


@router.get("/status", summary="Hardware Root of Trust status")
async def get_trust_status(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve TPM 2.0, Tegra security fuses, and cryptographic signing key status."""
    return global_hardware_rot.get_status()


@router.get("/public-key", summary="Get appliance public key (PEM)")
async def get_public_key() -> Response:
    """Retrieve public signing key PEM for external evidence validation."""
    pem_str = global_hardware_rot.public_key_pem
    return Response(content=pem_str, media_type="application/x-pem-file")


@router.post("/sign/alert/{alert_id}", summary="Sign a stored alert clip as evidence")
async def sign_alert_evidence(
    alert_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Produce a signed manifest for footage Sentinel recorded.

    The device key signs only clips that Sentinel itself stored for the
    caller's tenant, and only when the file on disk still matches the SHA-256
    recorded at finalization. Arbitrary uploaded bytes are never signed, so
    the device signature cannot be attached to forged footage.
    """
    result = await db.execute(
        select(AlertClip)
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.id == alert_id,
            Alert.tenant_id == current_user.tenant_id,
            AlertClip.recording_status == "ready",
        )
    )
    clip = result.scalar_one_or_none()
    if clip is None or not clip.sha256:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sealed evidence not found")
    root = Path(load_config().storage.clips_dir).resolve()
    path = Path(clip.file_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evidence file not found")
    observed = await asyncio.to_thread(_sha256_file, path)
    if observed != clip.sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Evidence file does not match its recorded hash; refusing to sign",
        )
    return global_evidence_signer.create_evidence_manifest_for_digest(
        tenant_id=current_user.tenant_id,
        evidence_type="video_clip",
        payload_sha256=observed,
        payload_size_bytes=path.stat().st_size,
        metadata={"alert_id": alert_id, "clip_id": clip.id},
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@router.post("/verify", summary="Verify evidence manifest and signature")
async def verify_evidence(
    payload: VerifyEvidenceRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify cryptographic digital signature and payload hash of an evidence manifest."""
    raw_bytes = None
    if payload.payload_base64:
        try:
            raw_bytes = base64.b64decode(payload.payload_base64)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid base64 payload: {str(e)}",
            )

    valid, reason = global_evidence_signer.verify_evidence_manifest(
        manifest=payload.manifest,
        payload_bytes=raw_bytes,
    )
    return {
        "valid": valid,
        "message": reason,
        "evidence_id": payload.manifest.get("evidence", {}).get("evidence_id"),
        "timestamp": payload.manifest.get("evidence", {}).get("timestamp"),
    }


from sentinel.api.provenance import router as provenance_router  # noqa: E402

router.include_router(provenance_router)
