"""Hardware Root of Trust & Evidence Signing API Router."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
)
from sentinel.api.provenance import resolve_tenant_clip_path
from sentinel.config import load_config
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User
from sentinel.security.hardware_rot import (
    global_evidence_signer,
    global_hardware_rot,
)
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/trust", tags=["trust"])


class VerifyEvidenceRequest(BaseModel):
    manifest: dict[str, Any] = Field(..., description="Complete evidence manifest JSON")
    payload_base64: str | None = Field(
        None,
        max_length=24_000_000,
        description="Optional Base64 encoded payload to verify hash against manifest",
    )
    file_base64: str | None = Field(
        None,
        max_length=24_000_000,
        description="Optional alias for Base64 encoded payload",
    )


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
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Produce a signed manifest for footage Sentinel recorded (owner/admin only)."""
    require_owner_or_admin(current_user)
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sealed evidence not found",
        )

    path = resolve_tenant_clip_path(
        clip.file_path,
        clips_dir=load_config().storage.clips_dir,
        tenant_id=current_user.tenant_id,
    )
    if path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Evidence file not found",
        )

    observed, size_bytes = await asyncio.to_thread(_sha256_and_size, path)
    if observed != clip.sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Evidence file does not match its recorded hash; refusing to sign",
        )

    manifest = await asyncio.to_thread(
        global_evidence_signer.create_evidence_manifest_for_digest,
        tenant_id=current_user.tenant_id,
        evidence_type="video_clip",
        payload_sha256=observed,
        payload_size_bytes=size_bytes,
        metadata={"alert_id": alert_id, "clip_id": clip.id},
    )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="trust.sign_alert_evidence",
        resource_type="alert",
        resource_id=str(alert_id),
        details={
            "clip_id": clip.id,
            "sha256": observed,
            "evidence_id": manifest.get("evidence", {}).get("evidence_id"),
        },
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return manifest


def _sha256_and_size(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest(), path.stat().st_size


def _decode_and_verify_manifest_sync(
    manifest: dict[str, Any],
    b64_payload: str | None,
) -> tuple[bool, str]:
    raw_bytes: bytes | None = None
    if b64_payload:
        raw_bytes = base64.b64decode(b64_payload)

    evidence = manifest.get("evidence")
    sig_info = manifest.get("signature")
    if not isinstance(evidence, dict) or not isinstance(sig_info, dict):
        return False, "Missing evidence or signature block in manifest"

    # Defeat BYOK (Bring-Your-Own-Key) forgery: reject any manifest supplying an
    # external public_key_pem or public_key_fingerprint not present in the appliance's
    # Hardware Root of Trust epoch ledger, and force verification against internal RoT keys.
    epoch_records = global_hardware_rot.get_epoch_history()
    trusted_pems = {
        str(rec.get("public_key_pem") or "").strip()
        for rec in epoch_records
        if rec.get("public_key_pem")
    }
    trusted_pems.add(global_hardware_rot.public_key_pem.strip())
    trusted_fps = {
        str(rec.get("public_key_fingerprint") or "").strip()
        for rec in epoch_records
        if rec.get("public_key_fingerprint")
    }
    trusted_fps.add(global_hardware_rot.public_key_fingerprint.strip())

    caller_pem = sig_info.get("public_key_pem")
    if caller_pem is not None:
        if not isinstance(caller_pem, str) or caller_pem.strip() not in trusted_pems:
            return False, "Untrusted public key: key does not belong to appliance Hardware Root of Trust"

    caller_fp = evidence.get("public_key_fingerprint")
    if caller_fp is not None:
        if not isinstance(caller_fp, str) or caller_fp.strip() not in trusted_fps:
            return False, "Untrusted public key fingerprint in manifest"

    epoch_id = evidence.get("epoch_id")
    if epoch_id is not None:
        if isinstance(epoch_id, bool) or not isinstance(epoch_id, int):
            return False, "Invalid epoch_id in manifest"
        matching_rec = next(
            (r for r in epoch_records if r.get("epoch_id") == epoch_id),
            None,
        )
        if matching_rec is None:
            return False, "Unknown signing epoch in manifest"
        if caller_pem and str(matching_rec.get("public_key_pem") or "").strip() != caller_pem.strip():
            return False, "Manifest public key does not match declared signing epoch"

    sanitized_manifest = {
        **manifest,
        "signature": {
            **sig_info,
            "public_key_pem": None,
        },
    }
    return global_evidence_signer.verify_evidence_manifest(
        manifest=sanitized_manifest,
        payload_bytes=raw_bytes,
    )


@router.post("/verify", summary="Verify evidence manifest and signature")
async def verify_evidence(
    payload: VerifyEvidenceRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify cryptographic digital signature and payload hash of a tenant's evidence manifest."""
    evidence = payload.manifest.get("evidence")
    if not isinstance(evidence, dict):
        return {
            "valid": False,
            "message": "Missing evidence block in manifest",
            "evidence_id": None,
            "timestamp": None,
        }

    manifest_tenant_id = evidence.get("tenant_id")
    if (
        isinstance(manifest_tenant_id, bool)
        or not isinstance(manifest_tenant_id, int)
        or manifest_tenant_id != current_user.tenant_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Evidence manifest does not belong to your organization",
        )

    b64_data = payload.payload_base64 or payload.file_base64
    try:
        valid, reason = await asyncio.to_thread(
            _decode_and_verify_manifest_sync,
            payload.manifest,
            b64_data,
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 payload",
        ) from None

    return {
        "valid": valid,
        "message": reason,
        "evidence_id": evidence.get("evidence_id"),
        "timestamp": evidence.get("timestamp"),
    }


class TPMQuoteRequest(BaseModel):
    nonce_hex: str = Field(..., min_length=32, max_length=128)


@router.get("/pq-status", summary="Hybrid Post-Quantum signature readiness (F4.14)")
async def get_pq_status(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from sentinel.security.pq_tpm_quote import HybridPQSigner

    signer = HybridPQSigner()
    return {
        "scheme": signer.scheme_name,
        "pq_scheme": "ML-DSA-65" if signer._pq_backend else "Ed25519-only (ML-DSA-65 unprovisioned)",
        "pq_active": signer._pq_backend is not None,
        "epoch_id": global_hardware_rot.current_epoch_id,
    }


@router.post("/tpm-quote", summary="Generate fresh-nonce TPM 2.0 PCR quote (F4.14)")
async def create_tpm_quote(
    body: TPMQuoteRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from sentinel.security.pq_tpm_quote import TPM2QuoteAttestor

    attestor = TPM2QuoteAttestor()
    try:
        return attestor.generate_quote(nonce_hex=body.nonce_hex)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


from sentinel.api.provenance import router as provenance_router  # noqa: E402

router.include_router(provenance_router)
