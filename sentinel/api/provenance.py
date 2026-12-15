"""Provenance Attestation, Forward-Secure RoT Epochs, Owner Quorum Keys & Single-Use WS Tickets API."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
import redis.asyncio as redis_async
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.footage.policy import require_footage_owner
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User
from sentinel.provenance.gop_ring import verify_gop_sei_chain
from sentinel.provenance.key_vault import sync_vault_epochs_to_db
from sentinel.provenance.models import ProvenanceReceipt, ensure_provenance_tables
from sentinel.provenance.quorum_sig import (
    register_owner_approval_key,
    verify_provenance_receipt,
)
from sentinel.security.hardware_rot import global_hardware_rot
from sentinel.security.merkle_audit import global_merkle_engine

router = APIRouter(prefix="/provenance", tags=["provenance"])

TICKET_PREFIX = "sentinel:prov:ticket:"
TICKET_TTL_SECONDS = 15

_ATOMIC_GETDEL_LUA = """
local val = redis.call('GET', KEYS[1])
if val then
    redis.call('DEL', KEYS[1])
end
return val
"""


class _InMemoryTicketFallback:
    """Thread-safe atomic NX+TTL+GETDEL store used only when Redis is unreachable in local tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, str]] = {}

    def set(self, key: str, value: str, *, nx: bool = False, ex: int = 15) -> bool:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if nx and key in self._entries:
                return False
            self._entries[key] = (now + float(ex), value)
            return True

    def getdel(self, key: str) -> str | None:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            item = self._entries.pop(key, None)
            return item[1] if item is not None else None

    def _prune(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._entries.items() if exp <= now]
        for k in expired:
            self._entries.pop(k, None)


_fallback_ticket_store = _InMemoryTicketFallback()


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def issue_provenance_ws_ticket(
    redis_client: Any,
    *,
    tenant_id: int,
    user_id: int,
    scope: str = "provenance_stream",
    alert_id: int | None = None,
    ttl_seconds: int = TICKET_TTL_SECONDS,
) -> dict[str, Any]:
    """Issue a single-use provenance ticket via Redis ``SET key claims NX EX 15``."""
    ttl = max(1, min(60, int(ttl_seconds)))
    claims = {
        "tenant_id": int(tenant_id),
        "user_id": int(user_id),
        "scope": scope,
        "alert_id": alert_id,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }
    claims_json = json.dumps(claims, sort_keys=True, separators=(",", ":"))

    for _ in range(5):
        nonce = secrets.token_urlsafe(24)
        key = f"{TICKET_PREFIX}{nonce}"
        stored = await _maybe_await(
            redis_client.set(key, claims_json, nx=True, ex=ttl)
        )
        if stored:
            return {
                "ticket": nonce,
                "expires_in": ttl,
                "single_use": True,
                "scope": scope,
            }
    raise RuntimeError("Could not allocate unique single-use provenance ticket")


async def consume_provenance_ws_ticket(
    redis_client: Any,
    ticket: str,
    *,
    expected_tenant_id: int | None = None,
    expected_scope: str | None = None,
) -> dict[str, Any] | None:
    """Atomically consume and delete a single-use provenance ticket (`GETDEL`).

    Returns the claims dictionary on first use and ``None`` on replay, expiry, or mismatch.
    """
    cleaned = ticket.strip()
    if not cleaned or len(cleaned) > 128:
        return None
    key = f"{TICKET_PREFIX}{cleaned}"

    if hasattr(redis_client, "getdel"):
        raw = await _maybe_await(redis_client.getdel(key))
    elif hasattr(redis_client, "eval"):
        raw = await _maybe_await(redis_client.eval(_ATOMIC_GETDEL_LUA, 1, key))
    else:
        return None

    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        claims = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(claims, dict):
        return None
    if expected_tenant_id is not None and claims.get("tenant_id") != int(expected_tenant_id):
        return None
    if expected_scope is not None and claims.get("scope") != expected_scope:
        return None
    return claims


async def get_provenance_redis() -> Any:
    """Provide async Redis connection for single-use tickets (or local test fallback if offline)."""
    cfg = load_config()
    client = redis_async.from_url(cfg.redis.url, decode_responses=True)
    try:
        await client.ping()
    except Exception:
        try:
            await client.aclose()
        except Exception:
            pass
        yield _fallback_ticket_store
        return
    try:
        yield client
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class VerifyClipPayload(BaseModel):
    clip_base64: str = Field(..., description="Base64-encoded Annex-B or MP4 video bitstream")
    expected_camera_id: int | None = Field(default=None)
    expected_gop_merkle_root: str | None = Field(default=None, max_length=64)
    expected_gop_count: int | None = Field(default=None, ge=1)
    codec: Literal["h264", "hevc"] = Field(default="h264")


class RegisterOwnerKeyPayload(BaseModel):
    public_key_b64: str = Field(
        ...,
        min_length=16,
        max_length=4096,
        description="Owner Ed25519 or WebAuthn P-256 public key (Base64 or PEM)",
    )
    algorithm: str = Field(default="Ed25519", max_length=32)
    label: str = Field(default="", max_length=128)


class IssueWsTicketPayload(BaseModel):
    scope: str = Field(default="provenance_stream", min_length=1, max_length=64)
    alert_id: int | None = Field(default=None, ge=1)


class ConsumeWsTicketPayload(BaseModel):
    ticket: str = Field(..., min_length=8, max_length=128)
    expected_scope: str | None = Field(default=None, max_length=64)


@router.get("/receipts/{alert_id}", summary="Get and verify provenance receipt for an alert clip")
async def get_provenance_receipt(
    alert_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    await ensure_provenance_tables(db)
    alert = await db.scalar(
        select(Alert).where(
            Alert.id == alert_id,
            Alert.tenant_id == current_user.tenant_id,
        )
    )
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")

    receipt = await db.scalar(
        select(ProvenanceReceipt)
        .where(
            ProvenanceReceipt.tenant_id == current_user.tenant_id,
            ProvenanceReceipt.alert_id == alert_id,
        )
        .order_by(ProvenanceReceipt.id.desc())
        .limit(1)
    )
    if receipt is None:
        clip = await db.scalar(select(AlertClip).where(AlertClip.alert_id == alert_id))
        if clip is not None and clip.sha256:
            receipt = await db.scalar(
                select(ProvenanceReceipt)
                .where(
                    ProvenanceReceipt.tenant_id == current_user.tenant_id,
                    ProvenanceReceipt.clip_sha256 == clip.sha256,
                )
                .order_by(ProvenanceReceipt.id.desc())
                .limit(1)
            )
    if receipt is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Provenance receipt not found for alert",
        )

    observed_sha: str | None = None
    clips_root = Path(load_config().storage.clips_dir).resolve()
    clip_path = Path(receipt.clip_path).resolve()
    if clip_path.is_relative_to(clips_root) and clip_path.is_file():
        observed_sha = await asyncio.to_thread(_sha256_file, clip_path)

    sig_valid, message = verify_provenance_receipt(
        receipt,
        rot=global_hardware_rot,
        observed_clip_sha256=observed_sha,
    )
    return {
        "id": receipt.id,
        "alert_id": alert_id,
        "tenant_id": receipt.tenant_id,
        "camera_id": receipt.camera_id,
        "clip_sha256": receipt.clip_sha256,
        "observed_clip_sha256": observed_sha,
        "gop_count": receipt.gop_count,
        "gop_merkle_root": receipt.gop_merkle_root,
        "sei_chain_head": receipt.sei_chain_head,
        "sei_chain_valid": receipt.sei_chain_valid,
        "remux_mode": receipt.remux_mode,
        "gop_forensic_score": receipt.gop_forensic_score,
        "model_sha256": receipt.model_sha256,
        "trt_hmac": receipt.trt_hmac,
        "calibration_version": receipt.calibration_version,
        "epoch_id": receipt.epoch_id,
        "public_key_fingerprint": receipt.public_key_fingerprint,
        "signature_b64": receipt.signature_b64,
        "verified": sig_valid,
        "message": message,
        "created_at": receipt.created_at.isoformat(),
    }


@router.post("/verify-clip", summary="Verify SEI-chained GOP integrity of a clip bitstream")
async def verify_clip_provenance(
    payload: VerifyClipPayload,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        bitstream = base64.b64decode(payload.clip_base64)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 clip payload: {exc}",
        ) from exc

    verdict = verify_gop_sei_chain(
        bitstream,
        rot=global_hardware_rot,
        expected_camera_id=payload.expected_camera_id,
        expected_gop_merkle_root=payload.expected_gop_merkle_root,
        expected_gop_count=payload.expected_gop_count,
        codec=payload.codec,
    )
    return {
        "valid": verdict.valid,
        "gop_count": verdict.gop_count,
        "gop_merkle_root": verdict.gop_merkle_root,
        "sei_chain_head": verdict.sei_chain_head,
        "epochs_seen": list(verdict.epochs_seen),
        "corrupted_gop_seq": verdict.corrupted_gop_seq,
        "reason": verdict.reason,
    }


@router.get("/epochs", summary="List forward-secure RoT public key epoch ledger")
async def list_rot_epochs(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    await sync_vault_epochs_to_db(db, global_hardware_rot.vault)
    await db.commit()
    return {
        "vault_id": global_hardware_rot.vault.vault_id,
        "current_epoch_id": global_hardware_rot.current_epoch_id,
        "backend_type": global_hardware_rot.vault.backend_type,
        "tpm_2_0_present": global_hardware_rot.vault.tpm_device_present,
        "epochs": global_hardware_rot.get_epoch_history(),
    }


@router.post("/epochs/rotate", summary="Advance forward-secure RoT signing epoch (owner)")
async def rotate_rot_epoch(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    require_footage_owner(current_user)
    record = global_hardware_rot.rotate_epoch()
    await sync_vault_epochs_to_db(db, global_hardware_rot.vault)
    await global_merkle_engine.append_block(
        db,
        tenant_id=current_user.tenant_id,
        action="provenance.epoch_rotated",
        payload={
            "vault_id": record.vault_id,
            "epoch_id": record.epoch_id,
            "public_key_fingerprint": record.public_key_fingerprint,
        },
        actor_id=current_user.id,
        commit=False,
    )
    await db.commit()
    return {
        "rotated": True,
        "epoch": asdict(record),
    }


@router.post("/owner-keys", summary="Register owner Ed25519/WebAuthn quorum approval key")
async def create_owner_approval_key(
    payload: RegisterOwnerKeyPayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    require_footage_owner(current_user)
    try:
        row = await register_owner_approval_key(
            db,
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            public_key_b64=payload.public_key_b64,
            algorithm=payload.algorithm,
            label=payload.label,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    await global_merkle_engine.append_block(
        db,
        tenant_id=current_user.tenant_id,
        action="provenance.owner_key_registered",
        payload={
            "key_id": row.key_id,
            "algorithm": row.algorithm,
            "label": row.label,
        },
        actor_id=current_user.id,
        commit=False,
    )
    await db.commit()
    return {
        "key_id": row.key_id,
        "tenant_id": row.tenant_id,
        "user_id": row.user_id,
        "algorithm": row.algorithm,
        "label": row.label,
        "is_active": row.is_active,
        "created_at": row.created_at.isoformat(),
    }


@router.post("/ws-ticket", summary="Issue single-use 15s Redis ticket for provenance stream/export")
async def create_provenance_ws_ticket(
    payload: IssueWsTicketPayload | None = None,
    current_user: User = Depends(get_current_user),
    redis_client: Any = Depends(get_provenance_redis),
) -> dict[str, Any]:
    scope = payload.scope if payload is not None else "provenance_stream"
    alert_id = payload.alert_id if payload is not None else None
    return await issue_provenance_ws_ticket(
        redis_client,
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        scope=scope,
        alert_id=alert_id,
        ttl_seconds=TICKET_TTL_SECONDS,
    )


@router.post("/ws-ticket/consume", summary="Atomically consume a single-use provenance ticket")
async def redeem_provenance_ws_ticket(
    payload: ConsumeWsTicketPayload,
    current_user: User = Depends(get_current_user),
    redis_client: Any = Depends(get_provenance_redis),
) -> dict[str, Any]:
    claims = await consume_provenance_ws_ticket(
        redis_client,
        payload.ticket,
        expected_tenant_id=current_user.tenant_id,
        expected_scope=payload.expected_scope,
    )
    if claims is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provenance ticket is invalid, expired, or already consumed",
        )
    return {"consumed": True, "claims": claims}
