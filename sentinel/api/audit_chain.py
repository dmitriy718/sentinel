"""Cryptographic Merkle Audit Trail & SEI Watermarking API Router.

The chain is written only by Sentinel (footage finalization, retention runs,
and owner change requests). Users can read, verify, and seal it, but cannot
append arbitrary entries.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_strict_owner,
)
from sentinel.footage.policy import require_footage_owner
from sentinel.models.audit_chain import MerkleAuditBlock, MerkleEpochSeal
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.security.merkle_audit import (
    MerkleTree,
    global_merkle_engine,
)
from sentinel.security.sei_watermark import global_sei_watermarker

router = APIRouter(prefix="/api/audit/chain", tags=["audit_chain"])

_UNSEALED_PROOF_WINDOW = 1000


class SealEpochRequest(BaseModel):
    start_sequence: int = Field(..., ge=1, description="Starting sequence number")
    end_sequence: int = Field(..., ge=1, description="Ending sequence number")


class VerifyWatermarkRequest(BaseModel):
    video_base64: str = Field(
        ...,
        max_length=24_000_000,
        description="Base64 encoded H.264/H.265 video clip or NAL unit",
    )


@router.get("/verify", summary="Verify complete Merkle audit chain integrity")
async def verify_audit_chain(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify contiguous cryptographic hash links across all audit blocks."""
    res = await db.execute(
        select(MerkleAuditBlock)
        .where(MerkleAuditBlock.tenant_id == current_user.tenant_id)
        .order_by(MerkleAuditBlock.sequence_number.asc())
    )
    blocks = list(res.scalars().all())

    valid, bad_seq, message = await asyncio.to_thread(
        global_merkle_engine.verify_chain_integrity, blocks
    )
    return {
        "valid": valid,
        "total_blocks": len(blocks),
        "corrupted_sequence_number": bad_seq,
        "message": message,
    }


@router.get("/blocks", summary="List audit chain blocks")
async def list_audit_blocks(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve paginated audit blocks for the current tenant (owner/admin only)."""
    require_owner_or_admin(current_user)

    total_count = int(
        (
            await db.scalar(
                select(func.count(MerkleAuditBlock.id)).where(
                    MerkleAuditBlock.tenant_id == current_user.tenant_id
                )
            )
        )
        or 0
    )

    res = await db.execute(
        select(MerkleAuditBlock)
        .where(MerkleAuditBlock.tenant_id == current_user.tenant_id)
        .order_by(MerkleAuditBlock.sequence_number.desc())
        .offset(offset)
        .limit(limit)
    )
    blocks = res.scalars().all()

    return {
        "total": total_count,
        "blocks": [
            {
                "id": b.id,
                "sequence_number": b.sequence_number,
                "prev_hash": b.prev_hash,
                "block_hash": b.block_hash,
                "actor_id": b.actor_id,
                "action": b.action,
                "payload": b.payload_json,
                "created_at": b.created_at.isoformat(),
            }
            for b in blocks
        ],
    }


@router.post("/seal", summary="Generate signed Merkle Epoch Seal")
async def seal_merkle_epoch(
    payload: SealEpochRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Seal a range of audit blocks into a signed Merkle Root (tenant owner only)."""
    require_footage_owner(current_user)
    require_strict_owner(current_user)
    if payload.end_sequence < payload.start_sequence:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="end_sequence must be >= start_sequence",
        )

    try:
        seal = await global_merkle_engine.seal_epoch(
            db=db,
            tenant_id=current_user.tenant_id,
            start_seq=payload.start_sequence,
            end_seq=payload.end_sequence,
        )
        return {
            "epoch_index": seal.epoch_index,
            "start_sequence": seal.start_sequence,
            "end_sequence": seal.end_sequence,
            "merkle_root": seal.merkle_root,
            "signature_base64": seal.signature_base64,
            "public_key_fingerprint": seal.public_key_fingerprint,
            "sealed_at": seal.sealed_at.isoformat(),
        }
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/proof/{sequence_number}", summary="Generate Merkle inclusion proof for audit block")
async def get_inclusion_proof(
    sequence_number: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate bounded epoch Merkle proof path for a given audit sequence number."""
    block_res = await db.execute(
        select(MerkleAuditBlock).where(
            MerkleAuditBlock.tenant_id == current_user.tenant_id,
            MerkleAuditBlock.sequence_number == sequence_number,
        )
    )
    target_block = block_res.scalar_one_or_none()
    if target_block is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Audit block sequence {sequence_number} not found",
        )

    seal = await db.scalar(
        select(MerkleEpochSeal)
        .where(
            MerkleEpochSeal.tenant_id == current_user.tenant_id,
            MerkleEpochSeal.start_sequence <= sequence_number,
            MerkleEpochSeal.end_sequence >= sequence_number,
        )
        .order_by(MerkleEpochSeal.epoch_index.desc())
        .limit(1)
    )
    if seal is not None:
        range_start = seal.start_sequence
        range_end = seal.end_sequence
    else:
        range_start = ((sequence_number - 1) // _UNSEALED_PROOF_WINDOW) * _UNSEALED_PROOF_WINDOW + 1
        range_end = range_start + _UNSEALED_PROOF_WINDOW - 1

    range_blocks_res = await db.execute(
        select(MerkleAuditBlock)
        .where(
            MerkleAuditBlock.tenant_id == current_user.tenant_id,
            MerkleAuditBlock.sequence_number >= range_start,
            MerkleAuditBlock.sequence_number <= range_end,
        )
        .order_by(MerkleAuditBlock.sequence_number.asc())
    )
    blocks = list(range_blocks_res.scalars().all())
    leaf_hashes = [b.block_hash for b in blocks]
    leaf_idx = next(
        (i for i, b in enumerate(blocks) if b.sequence_number == sequence_number),
        0,
    )

    tree = MerkleTree(leaf_hashes)
    proof = tree.get_proof(leaf_idx)
    seal_verified = global_merkle_engine.verify_epoch_seal(seal) if seal is not None else None
    inclusion_ok = MerkleTree.verify_proof(target_block.block_hash, proof, tree.root)

    return {
        "sequence_number": sequence_number,
        "epoch_index": seal.epoch_index if seal is not None else None,
        "range_start": range_start,
        "range_end": blocks[-1].sequence_number if blocks else range_end,
        "block_hash": target_block.block_hash,
        "merkle_root": tree.root,
        "proof_path": proof,
        "seal_verified": seal_verified,
        "valid": inclusion_ok and (seal_verified if seal_verified is not None else True),
    }


def _decode_and_verify_watermarks_sync(video_b64: str) -> list[dict[str, Any]]:
    video_bytes = base64.b64decode(video_b64)
    watermarks = global_sei_watermarker.extract_watermarks(video_bytes)
    results: list[dict[str, Any]] = []
    for wm in watermarks:
        valid, msg = global_sei_watermarker.verify_watermark(wm)
        results.append(
            {
                "valid": valid,
                "manifest": wm.get("manifest"),
                "message": msg,
            }
        )
    return results


@router.post("/watermark/verify", summary="Verify SEI NAL watermark in video stream")
async def verify_video_watermark(
    payload: VerifyWatermarkRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Extract and cryptographically verify all SEI watermarks within a video bitstream."""
    require_owner_or_admin(current_user)
    try:
        results = await asyncio.to_thread(
            _decode_and_verify_watermarks_sync,
            payload.video_base64,
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 video payload",
        ) from None

    referenced_cameras: set[int] = set()
    for res_item in results:
        manifest = res_item.get("manifest") or {}
        wm_tid = manifest.get("tenant_id")
        if wm_tid is not None and int(wm_tid) != int(current_user.tenant_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Watermark belongs to another tenant",
            )
        wm_cam = manifest.get("camera_id")
        if wm_cam is not None:
            referenced_cameras.add(int(wm_cam))
    if referenced_cameras:
        owned_rows = await db.execute(
            select(Camera.id).where(
                Camera.tenant_id == current_user.tenant_id,
                Camera.id.in_(referenced_cameras),
            )
        )
        owned_ids = {int(cid) for cid in owned_rows.scalars().all()}
        if not referenced_cameras.issubset(owned_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Watermark references a camera outside the authenticated tenant",
            )

    return {
        "watermarks_found": len(results),
        "all_valid": len(results) > 0 and all(r["valid"] for r in results),
        "results": results,
    }
