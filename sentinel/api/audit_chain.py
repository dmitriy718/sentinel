"""Cryptographic Merkle Audit Trail & SEI Watermarking API Router.

The chain is written only by Sentinel (footage finalization, retention runs,
and owner change requests). Users can read, verify, and seal it, but cannot
append arbitrary entries.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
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
from sentinel.middleware.rate_limit import enforce_rate_limit
from sentinel.models.audit_chain import MerkleAuditBlock, MerkleEpochSeal
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.security.merkle_audit import (
    GENESIS_PREV_HASH,
    compute_block_hash,
    global_merkle_engine,
)
from sentinel.security.sei_watermark import global_sei_watermarker
from sentinel.utils.tenant_scope import tenant_select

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


_VERIFY_BATCH_SIZE = 500


def _verify_chain_batch(
    blocks: list[MerkleAuditBlock],
    expected_seq: int,
    prev_hash: str,
) -> tuple[bool, int | None, str, int, str]:
    for b in blocks:
        if b.sequence_number != expected_seq:
            return (
                False,
                expected_seq,
                f"Missing audit block: expected sequence {expected_seq}, found {b.sequence_number}",
                expected_seq,
                prev_hash,
            )
        if b.prev_hash != prev_hash:
            return (
                False,
                b.sequence_number,
                f"Chain break at sequence {b.sequence_number}: expected prev_hash {prev_hash}, got {b.prev_hash}",
                expected_seq,
                prev_hash,
            )
        ts_str = getattr(b, "timestamp_iso", None) or b.created_at.isoformat()
        expected_hash = compute_block_hash(
            sequence_number=b.sequence_number,
            prev_hash=b.prev_hash,
            created_at_iso=ts_str,
            tenant_id=b.tenant_id,
            actor_id=b.actor_id,
            action=b.action,
            payload_json=b.payload_json,
        )
        if b.block_hash != expected_hash:
            return (
                False,
                b.sequence_number,
                f"Tampered block hash at sequence {b.sequence_number}: expected {expected_hash}, recorded {b.block_hash}",
                expected_seq,
                prev_hash,
            )
        prev_hash = b.block_hash
        expected_seq += 1
    return True, None, "", expected_seq, prev_hash


@router.get("/verify", summary="Verify complete Merkle audit chain integrity")
async def verify_audit_chain(
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Verify contiguous cryptographic hash links across all audit blocks in bounded batches."""
    await enforce_rate_limit(
        request,
        identity=f"tenant:{current_user.tenant_id}:user:{current_user.id}",
        group_override="audit_chain:verify",
        limit_override=(10, 60),
    )
    last_seq = 0
    expected_seq = 1
    prev_hash = GENESIS_PREV_HASH
    total_blocks = 0
    while True:
        res = await db.execute(
            tenant_select(
                MerkleAuditBlock,
                current_user.tenant_id,
                MerkleAuditBlock.sequence_number > last_seq,
            )
            .order_by(MerkleAuditBlock.sequence_number.asc())
            .limit(_VERIFY_BATCH_SIZE)
        )
        batch = list(res.scalars().all())
        if not batch:
            break
        valid, bad_seq, message, expected_seq, prev_hash = await asyncio.to_thread(
            _verify_chain_batch, batch, expected_seq, prev_hash
        )
        total_blocks += len(batch)
        if not valid:
            return {
                "valid": False,
                "total_blocks": total_blocks,
                "corrupted_sequence_number": bad_seq,
                "message": message,
            }
        last_seq = int(batch[-1].sequence_number)
        if len(batch) < _VERIFY_BATCH_SIZE:
            break

    return {
        "valid": True,
        "total_blocks": total_blocks,
        "corrupted_sequence_number": None,
        "message": (
            "Empty audit chain"
            if total_blocks == 0
            else f"Audit chain verified successfully across {total_blocks} blocks"
        ),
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
        tenant_select(MerkleAuditBlock, current_user.tenant_id)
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
        tenant_select(
            MerkleAuditBlock,
            current_user.tenant_id,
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
        tenant_select(
            MerkleEpochSeal,
            current_user.tenant_id,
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
        tenant_select(
            MerkleAuditBlock,
            current_user.tenant_id,
            MerkleAuditBlock.sequence_number >= range_start,
            MerkleAuditBlock.sequence_number <= range_end,
        )
        .order_by(MerkleAuditBlock.sequence_number.asc())
    )
    blocks = list(range_blocks_res.scalars().all())

    prev_anchor: MerkleAuditBlock | None = None
    if range_start > 1:
        prev_anchor = await db.scalar(
            tenant_select(
                MerkleAuditBlock,
                current_user.tenant_id,
                MerkleAuditBlock.sequence_number == range_start - 1,
            )
        )

    expected_end = (
        seal.end_sequence
        if seal is not None
        else max([sequence_number, *(b.sequence_number for b in blocks)])
    )

    result = await asyncio.to_thread(
        global_merkle_engine.verify_inclusion_proof,
        target_block=target_block,
        blocks=blocks,
        range_start=range_start,
        expected_end=expected_end,
        seal=seal,
        prev_block_before_range=prev_anchor,
        require_prev_anchor=(range_start > 1),
    )
    return result.to_api_dict()


def _decode_and_verify_watermarks_sync(video_b64: str) -> list[dict[str, Any]]:
    video_bytes = base64.b64decode(video_b64, validate=True)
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
        if wm_tid is not None:
            if isinstance(wm_tid, bool):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Invalid watermark tenant_id",
                )
            try:
                parsed_tid = int(wm_tid)
            except (ValueError, TypeError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Invalid watermark tenant_id",
                ) from exc
            if parsed_tid != int(current_user.tenant_id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Watermark belongs to another tenant",
                )
        wm_cam = manifest.get("camera_id")
        if wm_cam is not None:
            if isinstance(wm_cam, bool):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Invalid watermark camera_id",
                )
            try:
                parsed_cam = int(wm_cam)
            except (ValueError, TypeError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Invalid watermark camera_id",
                ) from exc
            referenced_cameras.add(parsed_cam)
    if referenced_cameras:
        owned_rows = await db.execute(
            tenant_select(
                Camera,
                current_user.tenant_id,
                Camera.id.in_(referenced_cameras),
            )
        )
        owned_ids = {int(cam.id) for cam in owned_rows.scalars().all()}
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
