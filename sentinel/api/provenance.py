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

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
import redis.asyncio as redis_async
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_platform_admin,
    require_strict_owner,
)
from sentinel.config import load_config
from sentinel.footage.policy import require_footage_owner
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.provenance.gop_ring import verify_gop_sei_chain
from sentinel.provenance.key_vault import sync_vault_epochs_to_db
from sentinel.provenance.models import (
    OwnerApprovalKey,
    ProvenanceReceipt,
    ensure_provenance_tables,
)
from sentinel.provenance.quorum_sig import (
    register_owner_approval_key,
    verify_owner_detached_signature,
    verify_provenance_receipt,
)
from sentinel.security.hardware_rot import global_hardware_rot
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.security.sei_watermark import global_sei_watermarker
from sentinel.utils.audit import log_audit
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select

router = APIRouter(prefix="/provenance", tags=["provenance"])

TICKET_PREFIX = "sentinel:prov:ticket:"
TICKET_TTL_SECONDS = 15
MAX_OWNER_KEYS_PER_USER = 5
EPOCH_ROTATE_COOLDOWN_S = 10.0

ProvenanceTicketScope = Literal[
    "provenance_stream",
    "clip_export",
    "live_seal",
    "receipt_verify",
]

_epoch_rotate_lock = threading.Lock()
_last_owner_epoch_rotate_mono: float = -1000.0

_ATOMIC_GETDEL_LUA = """
local val = redis.call('GET', KEYS[1])
if val then
    redis.call('DEL', KEYS[1])
end
return val
"""


class _InMemoryTicketFallback:
    """Thread-safe atomic NX+TTL+GETDEL store used only when Redis is unreachable in non-production."""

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


def resolve_tenant_clip_path(
    raw_path: str | None,
    *,
    clips_dir: str,
    tenant_id: int,
    environment: str | None = None,
) -> Path | None:
    """Resolve a clip path enforcing strict tenant directory containment.

    In ``production``, paths MUST reside inside ``clips_dir / str(tenant_id)``
    with zero legacy flat fallback. Outside production, a legacy flat file
    directly inside ``clips_dir`` (never another tenant's subdirectory) is
    permitted for backwards-compatible fixtures.
    """
    if not raw_path:
        return None
    p = Path(raw_path)
    if p.is_symlink():
        return None
    clips_root = Path(clips_dir).resolve()
    tenant_root = (clips_root / str(int(tenant_id))).resolve()
    resolved = p.resolve()
    if resolved.is_relative_to(tenant_root) and resolved.is_file():
        return resolved
    active_env = (
        environment if environment is not None else load_config().environment
    ).strip().lower()
    if active_env == "production":
        return None
    # Legacy flat non-production path directly inside clips_dir (never another tenant's subdirectory)
    if resolved.parent == clips_root and resolved.is_file():
        return resolved
    return None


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
    expected_user_id: int | None = None,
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
    if expected_user_id is not None and claims.get("user_id") != int(expected_user_id):
        return None
    if expected_scope is not None and claims.get("scope") != expected_scope:
        return None
    return claims


async def get_provenance_redis() -> Any:
    """Provide async Redis connection for single-use tickets (fails closed in production)."""
    cfg = load_config()
    client = redis_async.from_url(
        cfg.redis.url,
        decode_responses=True,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
    )
    try:
        await asyncio.wait_for(client.ping(), timeout=1.0)
    except Exception as exc:
        try:
            await client.aclose()
        except Exception:
            pass
        if cfg.environment == "production":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Provenance ticket broker is unavailable",
            ) from exc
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
    clip_base64: str = Field(
        ...,
        max_length=24_000_000,
        description="Base64-encoded Annex-B or MP4 video bitstream",
    )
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
    authorizing_signature_b64: str | None = Field(default=None, max_length=2048)
    authorizing_key_id: str | None = Field(default=None, max_length=64)


class RevokeOwnerKeyPayload(BaseModel):
    authorizing_signature_b64: str | None = Field(default=None, max_length=2048)
    authorizing_key_id: str | None = Field(default=None, max_length=64)


class IssueWsTicketPayload(BaseModel):
    scope: ProvenanceTicketScope = Field(default="provenance_stream")
    alert_id: int | None = Field(default=None, ge=1)


class ConsumeWsTicketPayload(BaseModel):
    ticket: str = Field(..., min_length=8, max_length=128)
    expected_scope: ProvenanceTicketScope | None = Field(default=None)


@router.get("/receipts/{alert_id}", summary="Get and verify provenance receipt for an alert clip")
async def get_provenance_receipt(
    alert_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    await ensure_provenance_tables(db)
    alert = await get_tenant_entity(db, Alert, alert_id, current_user.tenant_id)
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")

    receipt = await db.scalar(
        tenant_select(
            ProvenanceReceipt,
            current_user.tenant_id,
            ProvenanceReceipt.alert_id == alert_id,
        )
        .order_by(ProvenanceReceipt.id.desc())
        .limit(1)
    )
    if receipt is None:
        clip = await db.scalar(select(AlertClip).where(AlertClip.alert_id == alert_id))
        if clip is not None and clip.sha256:
            receipt = await db.scalar(
                tenant_select(
                    ProvenanceReceipt,
                    current_user.tenant_id,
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
    cfg = load_config()
    clip_path = resolve_tenant_clip_path(
        receipt.clip_path,
        clips_dir=cfg.storage.clips_dir,
        tenant_id=current_user.tenant_id,
        environment=cfg.environment,
    )
    if clip_path is not None:
        observed_sha = await asyncio.to_thread(_sha256_file, clip_path)

    sig_valid, message = await asyncio.to_thread(
        verify_provenance_receipt,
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


def _decode_and_verify_clip_sync(
    clip_b64: str,
    owned_camera_ids: set[int],
    expected_camera_id: int | None,
    expected_gop_merkle_root: str | None,
    expected_gop_count: int | None,
    codec: Literal["h264", "hevc"],
) -> tuple[str | None, Any]:
    bitstream = base64.b64decode(clip_b64, validate=True)
    for wm in global_sei_watermarker.extract_watermarks(bitstream):
        manifest = wm.get("manifest") if isinstance(wm, dict) else None
        if isinstance(manifest, dict):
            raw_cid = manifest.get("camera_id")
            if isinstance(raw_cid, int) and not isinstance(raw_cid, bool):
                if raw_cid < 0 or raw_cid not in owned_camera_ids:
                    return ("forbidden_camera", None)
            elif isinstance(raw_cid, str):
                cleaned_cid = raw_cid.strip()
                if cleaned_cid.startswith("-") and cleaned_cid[1:].isdigit():
                    return ("forbidden_camera", None)
                if cleaned_cid.isdigit() and int(cleaned_cid) not in owned_camera_ids:
                    return ("forbidden_camera", None)

    verdict = verify_gop_sei_chain(
        bitstream,
        rot=global_hardware_rot,
        expected_camera_id=expected_camera_id,
        expected_gop_merkle_root=expected_gop_merkle_root,
        expected_gop_count=expected_gop_count,
        codec=codec,
    )
    return (None, verdict)


@router.post("/verify-clip", summary="Verify SEI-chained GOP integrity of a clip bitstream")
async def verify_clip_provenance(
    payload: VerifyClipPayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    cam_rows = await db.execute(
        tenant_select(Camera, current_user.tenant_id, Camera.deleted_at.is_(None))
    )
    owned_camera_ids = {int(cam.id) for cam in cam_rows.scalars().all()}
    if payload.expected_camera_id is not None and payload.expected_camera_id not in owned_camera_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Camera not found",
        )

    try:
        err_code, verdict = await asyncio.to_thread(
            _decode_and_verify_clip_sync,
            payload.clip_base64,
            owned_camera_ids,
            payload.expected_camera_id,
            payload.expected_gop_merkle_root,
            payload.expected_gop_count,
            payload.codec,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 clip payload",
        ) from exc

    if err_code == "forbidden_camera":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Clip SEI metadata references a camera outside your organization",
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
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return {
        "vault_id": global_hardware_rot.vault.vault_id,
        "current_epoch_id": global_hardware_rot.current_epoch_id,
        "backend_type": global_hardware_rot.vault.backend_type,
        "tpm_2_0_present": global_hardware_rot.vault.tpm_device_present,
        "epochs": global_hardware_rot.get_epoch_history(),
    }


@router.post("/epochs/rotate", summary="Advance forward-secure RoT signing epoch")
async def rotate_rot_epoch(
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    global _last_owner_epoch_rotate_mono

    if current_user.is_platform_admin:
        require_platform_admin(current_user)
    else:
        require_footage_owner(current_user)
        require_strict_owner(current_user)
        tenant_count = int((await db.scalar(select(func.count(Tenant.id)))) or 0)
        if tenant_count > 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform administrator access required to rotate appliance RoT epochs on multi-tenant installations",
            )
        now_mono = time.monotonic()
        with _epoch_rotate_lock:
            if now_mono - _last_owner_epoch_rotate_mono < EPOCH_ROTATE_COOLDOWN_S:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="RoT epoch rotation cooldown active; please wait 10 seconds",
                    headers={"Retry-After": "10"},
                )
            _last_owner_epoch_rotate_mono = now_mono

    record = await asyncio.to_thread(global_hardware_rot.rotate_epoch)
    await sync_vault_epochs_to_db(db, global_hardware_rot.vault)
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="provenance.epoch_rotated",
        resource_type="rot_epoch",
        resource_id=str(record.epoch_id),
        details={
            "vault_id": record.vault_id,
            "epoch_id": record.epoch_id,
            "public_key_fingerprint": record.public_key_fingerprint,
        },
        ip_address=request.client.host if request.client else None,
    )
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


def compute_owner_key_action_digest(
    action: str, tenant_id: int, user_id: int, target: dict[str, Any]
) -> str:
    canonical = json.dumps(
        {"action": action, "tenant_id": tenant_id, "user_id": user_id, "target": target},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


async def _require_existing_key_authorization(
    db: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    action: str,
    target: dict[str, Any],
    signature_b64: str | None,
    key_id: str | None,
) -> None:
    if not signature_b64:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Existing owner approval key signature required for key lifecycle changes",
        )
    stmt = tenant_select(
        OwnerApprovalKey,
        tenant_id,
        OwnerApprovalKey.user_id == user_id,
        OwnerApprovalKey.is_active.is_(True),
    )
    if key_id:
        stmt = stmt.where(OwnerApprovalKey.key_id == key_id)
    keys = list((await db.execute(stmt)).scalars().all())
    if not keys:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Matching active owner approval key not found",
        )
    digest_hex = compute_owner_key_action_digest(action, tenant_id, user_id, target)
    if not any(
        verify_owner_detached_signature(k.algorithm, k.public_key_b64, digest_hex, signature_b64)
        for k in keys
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid authorizing signature from existing owner approval key",
        )


@router.post("/owner-keys", summary="Register owner Ed25519/WebAuthn quorum approval key")
async def create_owner_approval_key(
    payload: RegisterOwnerKeyPayload,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    require_footage_owner(current_user)
    await ensure_provenance_tables(db)
    bind = db.bind
    if bind is not None and bind.dialect.name != "sqlite":
        await db.execute(
            select(User.id).where(User.id == current_user.id).with_for_update()
        )

    active_count = int(
        (
            await db.scalar(
                select(func.count(OwnerApprovalKey.id)).where(
                    OwnerApprovalKey.tenant_id == current_user.tenant_id,
                    OwnerApprovalKey.user_id == current_user.id,
                    OwnerApprovalKey.is_active.is_(True),
                )
            )
        )
        or 0
    )
    if active_count >= MAX_OWNER_KEYS_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"An owner may register at most {MAX_OWNER_KEYS_PER_USER} active approval keys",
        )
    if active_count > 0:
        await _require_existing_key_authorization(
            db,
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            action="owner_key.enroll",
            target={"algorithm": payload.algorithm, "public_key_b64": payload.public_key_b64},
            signature_b64=payload.authorizing_signature_b64,
            key_id=payload.authorizing_key_id,
        )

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

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="provenance.owner_key_registered",
        resource_type="owner_approval_key",
        resource_id=row.key_id,
        details={"algorithm": row.algorithm, "label": row.label},
        ip_address=request.client.host if request.client else None,
    )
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


@router.delete("/owner-keys/{key_id}", summary="Revoke owner approval key")
async def delete_owner_approval_key(
    key_id: str,
    request: Request,
    payload: RevokeOwnerKeyPayload | None = Body(default=None),
    x_authorizing_signature: str | None = Header(default=None, alias="X-Authorizing-Signature"),
    x_authorizing_key_id: str | None = Header(default=None, alias="X-Authorizing-Key-Id"),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    require_footage_owner(current_user)
    await ensure_provenance_tables(db)

    row = await db.scalar(
        tenant_select(
            OwnerApprovalKey,
            current_user.tenant_id,
            OwnerApprovalKey.key_id == key_id,
            OwnerApprovalKey.user_id == current_user.id,
            OwnerApprovalKey.is_active.is_(True),
        )
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Owner approval key not found",
        )

    auth_sig = (payload.authorizing_signature_b64 if payload else None) or x_authorizing_signature
    auth_kid = (payload.authorizing_key_id if payload else None) or x_authorizing_key_id
    await _require_existing_key_authorization(
        db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        action="owner_key.revoke",
        target={"key_id": key_id},
        signature_b64=auth_sig,
        key_id=auth_kid,
    )

    row.is_active = False
    row.revoked_at = datetime.now(timezone.utc)
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="provenance.owner_key_revoked",
        resource_type="owner_approval_key",
        resource_id=row.key_id,
        details={"algorithm": row.algorithm},
        ip_address=request.client.host if request.client else None,
    )
    await global_merkle_engine.append_block(
        db,
        tenant_id=current_user.tenant_id,
        action="provenance.owner_key_revoked",
        payload={"key_id": row.key_id, "algorithm": row.algorithm},
        actor_id=current_user.id,
        commit=False,
    )
    await db.commit()
    return {"key_id": row.key_id, "revoked": True}


@router.post("/ws-ticket", summary="Issue single-use 15s Redis ticket for provenance stream/export")
async def create_provenance_ws_ticket(
    payload: IssueWsTicketPayload | None = None,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    redis_client: Any = Depends(get_provenance_redis),
) -> dict[str, Any]:
    scope = payload.scope if payload is not None else "provenance_stream"
    alert_id = payload.alert_id if payload is not None else None
    if alert_id is not None:
        owned_alert = await get_tenant_entity(
            db, Alert, alert_id, current_user.tenant_id
        )
        if owned_alert is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Alert not found",
            )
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
        expected_user_id=current_user.id,
        expected_scope=payload.expected_scope,
    )
    if claims is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provenance ticket is invalid, expired, or already consumed",
        )
    return {"consumed": True, "claims": claims}


class VerifyC2PARequest(BaseModel):
    mp4_base64: str = Field(..., min_length=16, max_length=32_000_000)


@router.post("/verify-c2pa", summary="Verify C2PA JUMBF container signature and clip hash (F4.13)")
async def verify_c2pa_clip(
    payload: VerifyC2PARequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from sentinel.provenance.c2pa_tsa import verify_c2pa_bundle

    def _decode_and_verify() -> dict[str, Any]:
        mp4_bytes = base64.b64decode(payload.mp4_base64, validate=True)
        return verify_c2pa_bundle(mp4_bytes)

    try:
        return await asyncio.to_thread(_decode_and_verify)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid base64 MP4 payload") from exc
