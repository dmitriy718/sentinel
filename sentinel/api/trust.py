"""Hardware Root of Trust & Evidence Signing API Router."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from sentinel.api.deps import get_current_user
from sentinel.models.user import User
from sentinel.security.hardware_rot import (
    global_evidence_signer,
    global_hardware_rot,
)

router = APIRouter(prefix="/api/trust", tags=["trust"])


class SignEvidenceRequest(BaseModel):
    evidence_type: str = Field("alert_snapshot", description="Type of evidence: alert_snapshot, video_clip, incident_archive")
    payload_base64: str = Field(..., description="Base64 encoded binary evidence payload")
    metadata: dict[str, Any] | None = Field(None, description="Optional metadata to include in signed manifest")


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


@router.post("/sign", summary="Cryptographically sign evidence payload")
async def sign_evidence(
    payload: SignEvidenceRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate a signed, tamper-evident cryptographic evidence manifest."""
    try:
        raw_bytes = base64.b64decode(payload.payload_base64)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 payload: {str(e)}",
        )

    manifest = global_evidence_signer.create_evidence_manifest(
        tenant_id=current_user.tenant_id,
        evidence_type=payload.evidence_type,
        payload_bytes=raw_bytes,
        metadata=payload.metadata,
    )
    return manifest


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
