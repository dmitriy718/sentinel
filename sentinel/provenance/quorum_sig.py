"""Detached Ed25519/WebAuthn Quorum Signatures & Provenance Verdict Receipts.

Guarantees that raw SQLite row injection into ``footage_change_approvals`` or
post-approval mutation of ``footage_change_requests`` always fails closed prior
to destructive execution in ``sentinel.footage.executor``.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, utils as asym_utils
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.user import User
from sentinel.patterns.catalog import SCORER_VERSION
from sentinel.provenance.key_vault import KeyVault, sync_vault_epochs_to_db
from sentinel.provenance.models import (
    DetachedApprovalSignature,
    OwnerApprovalKey,
    ProvenanceReceipt,
    ensure_provenance_tables,
)
from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot
from sentinel.security.merkle_audit import canonical_json

SUPPORTED_OWNER_KEY_ALGORITHMS = frozenset({"Ed25519", "WebAuthn-ES256", "ES256"})


def _b64decode_flexible(data_b64: str) -> bytes:
    cleaned = data_b64.strip()
    pad = (-len(cleaned)) % 4
    if pad:
        cleaned += "=" * pad
    if "-" in cleaned or "_" in cleaned:
        return base64.urlsafe_b64decode(cleaned)
    return base64.b64decode(cleaned)


def compute_approval_canonical_digest(
    request_id: int,
    tenant_id: int,
    action: str,
    params: dict[str, Any] | None,
    approver_user_id: int,
) -> str:
    """Compute ``SHA256(request_id || tenant_id || action || canonical_json(params) || approver_user_id)``."""
    params_canonical = canonical_json(params or {})
    preimage = (
        f"{int(request_id)}|{int(tenant_id)}|{action}|"
        f"{params_canonical}|{int(approver_user_id)}"
    ).encode("utf-8")
    return hashlib.sha256(preimage).hexdigest()


def normalize_owner_algorithm(algorithm: str) -> str:
    cleaned = algorithm.strip()
    upper = cleaned.upper()
    if upper == "ED25519":
        return "Ed25519"
    if upper in ("WEBAUTHN-ES256", "ES256", "ECDSA-P256"):
        return "WebAuthn-ES256"
    raise ValueError(f"Unsupported owner approval key algorithm: {algorithm}")


def load_owner_public_key(
    algorithm: str,
    public_key_b64: str,
) -> ed25519.Ed25519PublicKey | ec.EllipticCurvePublicKey:
    """Validate and deserialize an owner's Ed25519 or WebAuthn P-256 public key."""
    norm_alg = normalize_owner_algorithm(algorithm)
    text = public_key_b64.strip()
    if text.startswith("-----BEGIN"):
        loaded = serialization.load_pem_public_key(text.encode("utf-8"))
    else:
        raw = _b64decode_flexible(text)
        if norm_alg == "Ed25519":
            if len(raw) == 32:
                loaded = ed25519.Ed25519PublicKey.from_public_bytes(raw)
            else:
                loaded = serialization.load_der_public_key(raw)
        else:
            if len(raw) in (33, 65):
                loaded = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
            else:
                loaded = serialization.load_der_public_key(raw)

    if norm_alg == "Ed25519":
        if not isinstance(loaded, ed25519.Ed25519PublicKey):
            raise ValueError("Public key is not an Ed25519 key")
        return loaded
    if not isinstance(loaded, ec.EllipticCurvePublicKey) or not isinstance(
        loaded.curve, ec.SECP256R1
    ):
        raise ValueError("Public key is not a P-256 (SECP256R1) WebAuthn key")
    return loaded


def verify_owner_detached_signature(
    algorithm: str,
    public_key_b64: str,
    canonical_digest_hex: str,
    signature_b64: str,
) -> bool:
    """Verify detached Ed25519 or WebAuthn-ES256 signature over ``canonical_digest_hex``."""
    try:
        pub = load_owner_public_key(algorithm, public_key_b64)
        sig_bytes = _b64decode_flexible(signature_b64)
        digest_raw = bytes.fromhex(canonical_digest_hex)
        digest_ascii = canonical_digest_hex.lower().encode("ascii")

        if isinstance(pub, ed25519.Ed25519PublicKey):
            for candidate_msg in (digest_raw, digest_ascii):
                try:
                    pub.verify(sig_bytes, candidate_msg)
                    return True
                except InvalidSignature:
                    continue
            return False

        # WebAuthn-ES256: accept DER ECDSA or 64-byte IEEE P1363 (r || s)
        der_sig = sig_bytes
        if len(sig_bytes) == 64:
            r_int = int.from_bytes(sig_bytes[:32], "big")
            s_int = int.from_bytes(sig_bytes[32:], "big")
            der_sig = asym_utils.encode_dss_signature(r_int, s_int)

        for candidate_msg in (digest_raw, digest_ascii):
            try:
                pub.verify(der_sig, candidate_msg, ec.ECDSA(hashes.SHA256()))
                return True
            except InvalidSignature:
                continue
        return False
    except Exception:
        return False


def _canonical_signed_at_iso(dt: datetime) -> str:
    if dt.tzinfo is not None:
        utc_dt = dt.astimezone(timezone.utc)
    else:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _build_vault_quorum_mac_preimage(
    *,
    approval_id: int,
    request_id: int,
    tenant_id: int,
    approver_user_id: int,
    decision: str,
    canonical_digest_sha256: str,
    signature_scheme: str,
    key_id: str | None,
    client_signature_b64: str | None,
    vault_epoch_id: int,
    nonce: str,
    signed_at: datetime | str,
) -> bytes:
    signed_at_str = (
        _canonical_signed_at_iso(signed_at)
        if isinstance(signed_at, datetime)
        else str(signed_at)
    )
    return (
        f"sentinel-quorum-sig-v1|{approval_id}|{request_id}|{tenant_id}|"
        f"{approver_user_id}|{decision}|{canonical_digest_sha256}|"
        f"{signature_scheme}|{key_id or ''}|{client_signature_b64 or ''}|"
        f"{vault_epoch_id}|{nonce}|{signed_at_str}"
    ).encode("utf-8")


async def register_owner_approval_key(
    session: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    public_key_b64: str,
    algorithm: str = "Ed25519",
    label: str = "",
    key_id: str | None = None,
) -> OwnerApprovalKey:
    """Validate and persist an owner's Ed25519/WebAuthn approval public key."""
    await ensure_provenance_tables(session)
    norm_alg = normalize_owner_algorithm(algorithm)
    pub = load_owner_public_key(norm_alg, public_key_b64)
    if isinstance(pub, ed25519.Ed25519PublicKey):
        normalized_b64 = base64.b64encode(
            pub.public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
    else:
        normalized_b64 = base64.b64encode(
            pub.public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ).decode("ascii")

    assigned_key_id = key_id or f"oak_{secrets.token_hex(8)}"
    row = OwnerApprovalKey(
        tenant_id=tenant_id,
        user_id=user_id,
        key_id=assigned_key_id,
        algorithm=norm_alg,
        public_key_b64=normalized_b64,
        label=label[:128],
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    await session.flush()
    return row


async def record_detached_approval_signature(
    session: AsyncSession,
    *,
    request: FootageChangeRequest,
    approval: FootageChangeApproval,
    user: User,
    signature_b64: str | None = None,
    key_id: str | None = None,
    vault: KeyVault | None = None,
) -> DetachedApprovalSignature:
    """Verify owner signature (if registered/supplied) and bind approval with a KeyVault MAC."""
    await ensure_provenance_tables(session)
    active_vault = vault or global_hardware_rot.vault

    digest_hex = compute_approval_canonical_digest(
        request_id=request.id,
        tenant_id=request.tenant_id,
        action=request.action,
        params=request.params,
        approver_user_id=user.id,
    )

    keys_res = await session.execute(
        select(OwnerApprovalKey)
        .where(
            OwnerApprovalKey.tenant_id == request.tenant_id,
            OwnerApprovalKey.user_id == user.id,
            OwnerApprovalKey.is_active.is_(True),
        )
        .order_by(OwnerApprovalKey.id.desc())
    )
    active_keys = list(keys_res.scalars().all())

    matched_key: OwnerApprovalKey | None = None
    if active_keys or signature_b64 is not None or key_id is not None:
        if not signature_b64:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Detached cryptographic signature required for owner with registered approval key",
            )
        candidates = (
            [k for k in active_keys if k.key_id == key_id]
            if key_id is not None
            else active_keys
        )
        if not candidates:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No matching active owner approval key found",
            )
        for candidate in candidates:
            if verify_owner_detached_signature(
                candidate.algorithm,
                candidate.public_key_b64,
                digest_hex,
                signature_b64,
            ):
                matched_key = candidate
                break
        if matched_key is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Detached owner approval signature verification failed",
            )
        scheme = (
            "owner_ed25519"
            if matched_key.algorithm == "Ed25519"
            else "owner_webauthn_es256"
        )
        resolved_key_id = matched_key.key_id
        resolved_sig = signature_b64.strip()
    else:
        scheme = "vault_attested_session"
        resolved_key_id = None
        resolved_sig = None

    nonce = secrets.token_hex(16)
    epoch_id = active_vault.current_epoch_id
    now = datetime.now(timezone.utc)
    mac_preimage = _build_vault_quorum_mac_preimage(
        approval_id=approval.id,
        request_id=request.id,
        tenant_id=request.tenant_id,
        approver_user_id=user.id,
        decision=approval.decision,
        canonical_digest_sha256=digest_hex,
        signature_scheme=scheme,
        key_id=resolved_key_id,
        client_signature_b64=resolved_sig,
        vault_epoch_id=epoch_id,
        nonce=nonce,
        signed_at=now,
    )
    mac_hex = active_vault.compute_quorum_mac(mac_preimage)

    existing_sig = await session.scalar(
        select(DetachedApprovalSignature).where(
            DetachedApprovalSignature.approval_id == approval.id
        )
    )
    if existing_sig is not None:
        existing_sig.decision = approval.decision
        existing_sig.canonical_digest_sha256 = digest_hex
        existing_sig.key_id = resolved_key_id
        existing_sig.signature_scheme = scheme
        existing_sig.client_signature_b64 = resolved_sig
        existing_sig.vault_epoch_id = epoch_id
        existing_sig.vault_mac_hex = mac_hex
        existing_sig.nonce = nonce
        existing_sig.signed_at = now
        await session.flush()
        return existing_sig

    row = DetachedApprovalSignature(
        approval_id=approval.id,
        request_id=request.id,
        tenant_id=request.tenant_id,
        approver_user_id=user.id,
        decision=approval.decision,
        canonical_digest_sha256=digest_hex,
        key_id=resolved_key_id,
        signature_scheme=scheme,
        client_signature_b64=resolved_sig,
        vault_epoch_id=epoch_id,
        vault_mac_hex=mac_hex,
        nonce=nonce,
        signed_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def verify_request_approval_signatures(
    session: AsyncSession,
    request: FootageChangeRequest,
    *,
    vault: KeyVault | None = None,
) -> tuple[bool, set[int], str | None]:
    """Re-verify every approval row's detached signature and KeyVault MAC before execution.

    Returns ``(all_rows_authentic, verified_approver_ids, error_reason)``.
    Any raw SQLite ``INSERT INTO footage_change_approvals`` or tampered request payload
    returns ``(False, ..., reason)`` so ``execute_approved_request`` fails closed.
    """
    await ensure_provenance_tables(session)
    active_vault = vault or global_hardware_rot.vault

    approvals_res = await session.execute(
        select(FootageChangeApproval)
        .where(
            FootageChangeApproval.request_id == request.id,
            FootageChangeApproval.decision.in_(("approve", "confirmed")),
        )
        .order_by(FootageChangeApproval.id.asc())
    )
    approvals = list(approvals_res.scalars().all())
    if not approvals:
        return False, set(), "No approval records found for change request"

    sig_res = await session.execute(
        select(DetachedApprovalSignature).where(
            DetachedApprovalSignature.request_id == request.id
        )
    )
    sigs_by_approval = {s.approval_id: s for s in sig_res.scalars().all()}

    verified_users: set[int] = set()
    for approval in approvals:
        sig_row = sigs_by_approval.get(approval.id)
        if sig_row is None:
            return (
                False,
                set(),
                f"Missing detached cryptographic signature for approval #{approval.id} (user {approval.user_id})",
            )
        if (
            sig_row.request_id != request.id
            or sig_row.tenant_id != request.tenant_id
            or sig_row.approver_user_id != approval.user_id
            or sig_row.decision != approval.decision
        ):
            return (
                False,
                set(),
                f"Detached signature metadata mismatch on approval #{approval.id}",
            )

        expected_digest = compute_approval_canonical_digest(
            request_id=request.id,
            tenant_id=request.tenant_id,
            action=request.action,
            params=request.params,
            approver_user_id=approval.user_id,
        )
        if not hmac.compare_digest(expected_digest, sig_row.canonical_digest_sha256.lower()):
            return (
                False,
                set(),
                f"Canonical request digest mismatch on approval #{approval.id}",
            )

        if getattr(sig_row, "signed_at", None) is None:
            return (
                False,
                set(),
                f"Missing signed_at timestamp on approval #{approval.id}",
            )
        mac_preimage = _build_vault_quorum_mac_preimage(
            approval_id=approval.id,
            request_id=request.id,
            tenant_id=request.tenant_id,
            approver_user_id=approval.user_id,
            decision=approval.decision,
            canonical_digest_sha256=sig_row.canonical_digest_sha256,
            signature_scheme=sig_row.signature_scheme,
            key_id=sig_row.key_id,
            client_signature_b64=sig_row.client_signature_b64,
            vault_epoch_id=sig_row.vault_epoch_id,
            nonce=sig_row.nonce,
            signed_at=sig_row.signed_at,
        )
        if not active_vault.verify_quorum_mac(mac_preimage, sig_row.vault_mac_hex):
            return (
                False,
                set(),
                f"KeyVault quorum MAC verification failed for approval #{approval.id}",
            )

        if sig_row.signature_scheme.startswith("owner_"):
            if not sig_row.key_id or not sig_row.client_signature_b64:
                return (
                    False,
                    set(),
                    f"Incomplete detached owner signature on approval #{approval.id}",
                )
            key_row = await session.scalar(
                select(OwnerApprovalKey).where(
                    OwnerApprovalKey.tenant_id == request.tenant_id,
                    OwnerApprovalKey.user_id == approval.user_id,
                    OwnerApprovalKey.key_id == sig_row.key_id,
                    OwnerApprovalKey.is_active.is_(True),
                )
            )
            if key_row is None:
                return (
                    False,
                    set(),
                    f"Owner approval key {sig_row.key_id} is missing or revoked",
                )
            if not verify_owner_detached_signature(
                key_row.algorithm,
                key_row.public_key_b64,
                expected_digest,
                sig_row.client_signature_b64,
            ):
                return (
                    False,
                    set(),
                    f"Detached owner signature verification failed for approval #{approval.id}",
                )
        else:
            # Reject session-only signatures if the owner had an active registered key when signing
            signed_naive = (
                sig_row.signed_at.replace(tzinfo=None)
                if getattr(sig_row, "signed_at", None) is not None and sig_row.signed_at.tzinfo is not None
                else getattr(sig_row, "signed_at", None)
            )
            owner_keys_res = await session.execute(
                select(OwnerApprovalKey).where(
                    OwnerApprovalKey.tenant_id == request.tenant_id,
                    OwnerApprovalKey.user_id == approval.user_id,
                )
            )
            for k in owner_keys_res.scalars().all():
                created_naive = (
                    k.created_at.replace(tzinfo=None)
                    if k.created_at.tzinfo is not None
                    else k.created_at
                )
                revoked_naive = (
                    k.revoked_at.replace(tzinfo=None)
                    if k.revoked_at is not None and k.revoked_at.tzinfo is not None
                    else k.revoked_at
                )
                if signed_naive is None or created_naive <= signed_naive:
                    if k.is_active or (revoked_naive is not None and revoked_naive > signed_naive):
                        return (
                            False,
                            set(),
                            f"Owner {approval.user_id} had an active approval key at signing; detached signature required",
                        )

        verified_users.add(approval.user_id)

    return True, verified_users, None


async def seal_provenance_receipt(
    session: AsyncSession,
    *,
    tenant_id: int,
    camera_id: int,
    clip_path: str,
    clip_sha256: str,
    gop_count: int,
    gop_merkle_root: str,
    sei_chain_head: str,
    sei_chain_valid: bool = True,
    remux_mode: str = "lossless_mp4_remux",
    gop_forensic_score: float | None = None,
    model_sha256: str | None = None,
    trt_hmac: str | None = None,
    calibration_version: str = SCORER_VERSION,
    alert_id: int | None = None,
    source_event_id: str | None = None,
    rot: HardwareRootOfTrust | None = None,
) -> ProvenanceReceipt:
    """Create and persist a forward-secure Ed25519-signed :class:`ProvenanceReceipt`."""
    active_rot = rot or global_hardware_rot
    await ensure_provenance_tables(session)
    await sync_vault_epochs_to_db(session, active_rot.vault)

    now = datetime.now(timezone.utc)
    with active_rot.vault._lock:
        epoch_id = active_rot.current_epoch_id
        pub_fp = active_rot.public_key_fingerprint
        payload: dict[str, Any] = {
            "version": "e4-provenance-v1",
            "tenant_id": int(tenant_id),
            "camera_id": int(camera_id),
            "alert_id": alert_id,
            "source_event_id": source_event_id,
            "clip_sha256": clip_sha256.lower(),
            "gop_count": int(gop_count),
            "gop_merkle_root": gop_merkle_root.lower(),
            "sei_chain_head": sei_chain_head.lower(),
            "sei_chain_valid": bool(sei_chain_valid),
            "remux_mode": remux_mode,
            "gop_forensic_score": (
                round(float(gop_forensic_score), 6)
                if gop_forensic_score is not None
                else None
            ),
            "model_sha256": model_sha256,
            "trt_hmac": trt_hmac,
            "calibration_version": calibration_version,
            "epoch_id": epoch_id,
            "public_key_fingerprint": pub_fp,
            "sealed_at": now.isoformat(),
        }
        canonical_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig_raw = active_rot.sign_bytes(canonical_bytes)

    sig_b64 = base64.b64encode(sig_raw).decode("ascii")
    receipt = ProvenanceReceipt(
        tenant_id=tenant_id,
        camera_id=camera_id,
        alert_id=alert_id,
        source_event_id=source_event_id,
        clip_path=clip_path,
        clip_sha256=clip_sha256.lower(),
        gop_count=gop_count,
        gop_merkle_root=gop_merkle_root.lower(),
        sei_chain_head=sei_chain_head.lower(),
        sei_chain_valid=sei_chain_valid,
        remux_mode=remux_mode,
        gop_forensic_score=payload["gop_forensic_score"],
        model_sha256=model_sha256,
        trt_hmac=trt_hmac,
        calibration_version=calibration_version,
        epoch_id=epoch_id,
        public_key_fingerprint=pub_fp,
        signature_b64=sig_b64,
        canonical_payload=payload,
        created_at=now,
    )
    session.add(receipt)
    await session.flush()
    return receipt


def verify_provenance_receipt(
    receipt: ProvenanceReceipt,
    *,
    rot: HardwareRootOfTrust | None = None,
    observed_clip_sha256: str | None = None,
) -> tuple[bool, str]:
    """Verify Ed25519 epoch signature and digest bindings on a :class:`ProvenanceReceipt`."""
    active_rot = rot or global_hardware_rot
    if (
        observed_clip_sha256 is not None
        and observed_clip_sha256.lower() != receipt.clip_sha256.lower()
    ):
        return (
            False,
            f"Clip SHA-256 mismatch (recorded {receipt.clip_sha256}, observed {observed_clip_sha256})",
        )
    try:
        payload = receipt.canonical_payload
        if not isinstance(payload, dict):
            return False, "Malformed receipt canonical_payload"
        expected_bindings = {
            "version": "e4-provenance-v1",
            "tenant_id": int(receipt.tenant_id),
            "camera_id": int(receipt.camera_id),
            "alert_id": receipt.alert_id,
            "source_event_id": receipt.source_event_id,
            "clip_sha256": receipt.clip_sha256.lower(),
            "gop_count": int(receipt.gop_count),
            "gop_merkle_root": receipt.gop_merkle_root.lower(),
            "sei_chain_head": receipt.sei_chain_head.lower(),
            "sei_chain_valid": bool(receipt.sei_chain_valid),
            "remux_mode": receipt.remux_mode,
            "gop_forensic_score": (
                round(float(receipt.gop_forensic_score), 6)
                if receipt.gop_forensic_score is not None
                else None
            ),
            "model_sha256": receipt.model_sha256,
            "trt_hmac": receipt.trt_hmac,
            "calibration_version": receipt.calibration_version,
            "epoch_id": int(receipt.epoch_id),
            "public_key_fingerprint": receipt.public_key_fingerprint,
        }
        for col_name, col_val in expected_bindings.items():
            payload_val = payload.get(col_name)
            if isinstance(col_val, str) and isinstance(payload_val, str) and col_name in {
                "clip_sha256",
                "gop_merkle_root",
                "sei_chain_head",
            }:
                payload_val = payload_val.lower()
            if payload_val != col_val:
                return False, f"Receipt column {col_name!r} diverges from signed canonical payload"

        canonical_bytes = json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        sig_raw = base64.b64decode(receipt.signature_b64)
        valid = active_rot.verify_bytes(
            canonical_bytes,
            sig_raw,
            epoch_id=receipt.epoch_id,
            fingerprint=receipt.public_key_fingerprint,
        )
        if not valid:
            return False, f"Receipt Ed25519 signature invalid for epoch #{receipt.epoch_id}"
        return True, f"Verified provenance receipt signed under RoT epoch #{receipt.epoch_id}"
    except Exception as exc:
        return False, f"Receipt verification error: {exc}"
