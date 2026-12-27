"""Fleet OTA staged rollout, streaming artifact verification, health-gated activation, rollback & anti-rollback API router (F4.17 / Rank 35)."""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.contracts import OperationResult, record_durable_job_transition
from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.config import load_config
from sentinel.fleet.ota import (
    ARTIFACT_CHUNK_BYTES,
    DEFAULT_MAX_ARTIFACT_BYTES,
    OTAStateMachine,
    OTAStateTransitionError,
    OTAVerificationError,
    evaluate_canary_rollout,
    evaluate_health_gate,
    validate_bundle_id,
    verify_ota_artifact,
    verify_ota_manifest,
)
from sentinel.models.fleet import FleetOTABundle, OTAAntiRollbackState
from sentinel.models.user import User
from sentinel.security.merkle_audit import global_merkle_engine

router = APIRouter(prefix="/api/fleet/ota", tags=["fleet"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _require_owner_or_admin(user: User) -> User:
    if not user.is_active or (
        user.role not in {"owner", "admin"} and not user.is_platform_admin
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner or admin access required",
        )
    return user


_NONPROD_OTA_FALLBACK_ROOT: Path | None = None


def _ota_staging_root() -> Path:
    global _NONPROD_OTA_FALLBACK_ROOT
    override = os.getenv("SENTINEL_OTA_STAGING_DIR")
    if override and override.strip():
        root = Path(override.strip())
        root.mkdir(parents=True, exist_ok=True)
        return root

    config = load_config()
    preferred = Path(config.storage.backups_dir).parent / "ota"
    if config.environment == "production":
        preferred.mkdir(parents=True, exist_ok=True)
        return preferred

    try:
        preferred.mkdir(parents=True, exist_ok=True)
        return preferred
    except OSError:
        if _NONPROD_OTA_FALLBACK_ROOT is None or not _NONPROD_OTA_FALLBACK_ROOT.is_dir():
            _NONPROD_OTA_FALLBACK_ROOT = Path(
                tempfile.mkdtemp(prefix="sentinel-ota-staging-")
            )
            try:
                os.chmod(_NONPROD_OTA_FALLBACK_ROOT, 0o700)
            except OSError:
                pass
        return _NONPROD_OTA_FALLBACK_ROOT


def _tenant_staging_dir(tenant_id: int) -> Path:
    root = _ota_staging_root().resolve()
    tenant_dir = root / f"tenant_{int(tenant_id)}"
    tenant_dir.mkdir(parents=True, exist_ok=True)
    return tenant_dir


def _bundle_staging_dir(tenant_id: int, bundle_id: str) -> tuple[Path, Path]:
    clean_id = validate_bundle_id(bundle_id)
    tenant_dir = _tenant_staging_dir(tenant_id).resolve()
    bundle_dir = tenant_dir / clean_id
    bundle_dir.mkdir(parents=True, exist_ok=True)
    resolved_bundle = bundle_dir.resolve()
    if not resolved_bundle.is_relative_to(tenant_dir):
        raise OTAVerificationError("OTA bundle staging path escapes tenant root")
    return tenant_dir, resolved_bundle


def _max_artifact_bytes() -> int:
    raw = os.getenv("SENTINEL_OTA_MAX_ARTIFACT_BYTES")
    if raw and raw.strip():
        try:
            val = int(raw.strip())
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_MAX_ARTIFACT_BYTES


async def _get_or_create_anti_rollback_state(
    session: AsyncSession, tenant_id: int
) -> OTAAntiRollbackState:
    state = (
        await session.execute(
            select(OTAAntiRollbackState).where(
                OTAAntiRollbackState.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if state is None:
        state = OTAAntiRollbackState(
            tenant_id=tenant_id,
            highest_verified_sequence=0,
            active_sequence=0,
            active_bundle_id=None,
            previous_bundle_id=None,
            updated_at=_utcnow(),
        )
        session.add(state)
        await session.flush()
    return state


async def _get_bundle_for_tenant(
    session: AsyncSession, tenant_id: int, bundle_id: str
) -> FleetOTABundle:
    row = (
        await session.execute(
            select(FleetOTABundle).where(
                FleetOTABundle.tenant_id == tenant_id,
                FleetOTABundle.bundle_id == bundle_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="OTA bundle not found")
    return row


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _serialize_bundle(row: FleetOTABundle) -> dict[str, Any]:
    return {
        "id": row.id,
        "bundle_id": row.bundle_id,
        "ota_sequence": row.ota_sequence,
        "target_version": row.target_version,
        "manifest_sha256": row.manifest_sha256,
        "artifact_sha256": row.artifact_sha256,
        "artifact_size_bytes": row.artifact_size_bytes,
        "artifact_verified": bool(row.artifact_verified),
        "status": row.status,
        "staged_at": _iso(row.staged_at),
        "activated_at": _iso(row.activated_at),
        "rolled_back_at": _iso(row.rolled_back_at),
    }


def _safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


async def _execute_rollback(
    session: AsyncSession,
    row: FleetOTABundle,
    user: User,
    *,
    reason: str,
    details: dict[str, Any] | None = None,
    gate_details: dict[str, Any] | None = None,
) -> OTAAntiRollbackState:
    now = _utcnow()
    row.status = "rolled_back"
    row.rolled_back_at = now
    if gate_details is not None:
        row.health_gate_json = json.dumps(gate_details, sort_keys=True)

    state = await _get_or_create_anti_rollback_state(session, user.tenant_id)
    # Anti-rollback watermark is strictly monotonic and never decreases on rollback.
    state.highest_verified_sequence = max(
        int(state.highest_verified_sequence or 0),
        int(row.ota_sequence),
    )

    restored_bundle_id = state.active_bundle_id
    if state.active_bundle_id == row.id:
        restored_bundle_id = state.previous_bundle_id
        state.active_bundle_id = restored_bundle_id
        state.previous_bundle_id = None
        if restored_bundle_id is not None:
            prev_bundle = (
                await session.execute(
                    select(FleetOTABundle).where(
                        FleetOTABundle.id == restored_bundle_id,
                        FleetOTABundle.tenant_id == user.tenant_id,
                    )
                )
            ).scalar_one_or_none()
            state.active_sequence = (
                int(prev_bundle.ota_sequence) if prev_bundle is not None else 0
            )
        else:
            state.active_sequence = 0

    state.updated_at = now

    audit_payload = {
        "bundle_id": row.bundle_id,
        "bundle_db_id": row.id,
        "ota_sequence": row.ota_sequence,
        "target_version": row.target_version,
        "reason": reason,
        "restored_bundle_id": state.active_bundle_id,
        "active_sequence": state.active_sequence,
        "highest_verified_sequence": state.highest_verified_sequence,
        "details": details or {},
    }
    await global_merkle_engine.append_block(
        session,
        tenant_id=user.tenant_id,
        action="ota.rolled_back",
        payload=audit_payload,
        actor_id=user.id,
        commit=False,
    )
    return state


class OTABundleCreateRequest(BaseModel):
    manifest: dict[str, Any]
    manifest_sha256: str = Field(..., min_length=64, max_length=64)
    signature_b64: str = Field(..., min_length=8, max_length=8192)


class OTAActivateRequest(BaseModel):
    health_ok: bool = False
    error_rate_pct: float = Field(0.0, ge=0.0, le=100.0)
    crash_count: int = Field(0, ge=0)
    max_error_rate_pct: float = Field(5.0, ge=0.0, le=100.0)
    checks: dict[str, Any] = Field(default_factory=dict)


class CanaryReportRequest(BaseModel):
    healthy_nodes: int = Field(..., ge=0)
    total_nodes: int = Field(..., ge=1)
    crash_rate: float = Field(0.0, ge=0.0, le=1.0)


class OTARollbackRequest(BaseModel):
    reason: str = Field("operator_requested", min_length=1, max_length=256)


@router.get("/status")
async def get_ota_status(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return durable per-tenant anti-rollback watermark and active/previous OTA slot state."""
    _require_owner_or_admin(user)
    state = (
        await session.execute(
            select(OTAAntiRollbackState).where(
                OTAAntiRollbackState.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if state is None:
        return {
            "tenant_id": user.tenant_id,
            "highest_verified_sequence": 0,
            "active_sequence": 0,
            "active_bundle_id": None,
            "previous_bundle_id": None,
            "updated_at": None,
        }
    return {
        "tenant_id": state.tenant_id,
        "highest_verified_sequence": int(state.highest_verified_sequence),
        "active_sequence": int(state.active_sequence),
        "active_bundle_id": state.active_bundle_id,
        "previous_bundle_id": state.previous_bundle_id,
        "updated_at": _iso(state.updated_at),
    }


@router.post("/bundles", status_code=status.HTTP_201_CREATED)
async def create_ota_bundle(
    body: OTABundleCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Verify signed OTA manifest + canonical digest + monotonic anti-rollback and stage manifest."""
    require_owner(user)
    anti_rollback = await _get_or_create_anti_rollback_state(session, user.tenant_id)
    max_seq_res = await session.scalar(
        select(func.max(FleetOTABundle.ota_sequence)).where(
            FleetOTABundle.tenant_id == user.tenant_id
        )
    )
    current_seq = max(
        int(anti_rollback.highest_verified_sequence or 0),
        int(max_seq_res or 0),
    )

    try:
        verified_manifest_sha = verify_ota_manifest(
            body.manifest,
            body.signature_b64,
            current_sequence=current_seq,
            manifest_sha256=body.manifest_sha256,
        )
    except OTAVerificationError as exc:
        msg = str(exc)
        low = msg.lower()
        if "rollback" in low:
            code = status.HTTP_409_CONFLICT
        elif "production" in low and ("release-authority" in low or "vault key" in low):
            code = status.HTTP_403_FORBIDDEN
        else:
            code = status.HTTP_422_UNPROCESSABLE_CONTENT
        raise HTTPException(status_code=code, detail=msg) from exc

    bundle_id = str(body.manifest["bundle_id"])
    existing = (
        await session.execute(
            select(FleetOTABundle.id).where(
                FleetOTABundle.tenant_id == user.tenant_id,
                FleetOTABundle.bundle_id == bundle_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"OTA bundle_id {bundle_id!r} already exists",
        )

    row = FleetOTABundle(
        tenant_id=user.tenant_id,
        bundle_id=bundle_id,
        ota_sequence=int(body.manifest["ota_sequence"]),
        target_version=str(body.manifest["target_version"]),
        manifest_sha256=verified_manifest_sha,
        signature_b64=body.signature_b64,
        artifact_sha256=str(body.manifest["artifact_sha256"]).strip().lower(),
        artifact_verified=False,
        status="manifest_staged",
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"OTA bundle_id {bundle_id!r} already exists",
        ) from exc
    await session.refresh(row)
    return _serialize_bundle(row)


@router.post("/bundles/{bundle_id}/artifact")
async def upload_ota_artifact(
    bundle_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Stream-write an OTA artifact into tenant staging and verify SHA-256 against signed manifest."""
    require_owner(user)
    row = await _get_bundle_for_tenant(session, user.tenant_id, bundle_id)

    try:
        OTAStateMachine.assert_valid_transition(row.status, "artifact_verified")
    except OTAStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if not row.artifact_sha256:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Bundle manifest is missing artifact_sha256",
        )

    max_bytes = _max_artifact_bytes()
    try:
        tenant_dir, bundle_dir = _bundle_staging_dir(user.tenant_id, row.bundle_id)
    except OTAVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    fd, tmp_name = tempfile.mkstemp(prefix=".artifact-", suffix=".tmp", dir=str(bundle_dir))
    tmp_path = Path(tmp_name)
    final_path = bundle_dir / "artifact.bin"
    content_type = (request.headers.get("content-type") or "").lower()
    total_written = 0

    try:
        with os.fdopen(fd, "wb") as out_fh:
            if content_type.startswith("multipart/form-data"):
                form = await request.form()
                upload = form.get("file") or form.get("artifact")
                if upload is None or not hasattr(upload, "read"):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="Multipart upload must include a 'file' or 'artifact' field",
                    )
                while True:
                    chunk = await upload.read(ARTIFACT_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise HTTPException(
                            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail=f"Artifact exceeds maximum size of {max_bytes} bytes",
                        )
                    out_fh.write(chunk)
            elif content_type.startswith("application/json"):
                try:
                    payload = await request.json()
                except Exception as exc:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="Malformed JSON artifact payload",
                    ) from exc
                b64_data = payload.get("artifact_b64") if isinstance(payload, dict) else None
                if not isinstance(b64_data, str) or not b64_data.strip():
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="JSON upload must include non-empty 'artifact_b64'",
                    )
                max_b64_len = ((max_bytes + 2) // 3) * 4
                if len(b64_data) > max_b64_len:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Artifact exceeds maximum size of {max_bytes} bytes",
                    )
                try:
                    decoded = base64.b64decode(b64_data, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="Invalid base64 encoding in artifact_b64",
                    ) from exc
                total_written = len(decoded)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Artifact exceeds maximum size of {max_bytes} bytes",
                    )
                for offset in range(0, total_written, ARTIFACT_CHUNK_BYTES):
                    out_fh.write(decoded[offset : offset + ARTIFACT_CHUNK_BYTES])
            else:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise HTTPException(
                            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail=f"Artifact exceeds maximum size of {max_bytes} bytes",
                        )
                    out_fh.write(chunk)
            out_fh.flush()
            os.fsync(out_fh.fileno())

        if total_written <= 0:
            _safe_unlink(tmp_path)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Uploaded OTA artifact is empty",
            )

        try:
            matched, actual_sha256, size_bytes = verify_ota_artifact(
                tmp_path,
                row.artifact_sha256,
                max_bytes=max_bytes,
                allowed_root=tenant_dir,
            )
        except OTAVerificationError as exc:
            _safe_unlink(tmp_path)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc

        if not matched:
            _safe_unlink(tmp_path)
            row.artifact_verified = False
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "artifact_sha256_mismatch",
                    "expected_sha256": row.artifact_sha256,
                    "actual_sha256": actual_sha256,
                },
            )

        os.replace(tmp_path, final_path)
    except HTTPException:
        _safe_unlink(tmp_path)
        raise
    except Exception:
        _safe_unlink(tmp_path)
        raise

    row.artifact_verified = True
    row.artifact_path = str(final_path)
    row.artifact_size_bytes = size_bytes
    row.status = "artifact_verified"
    await session.commit()
    await session.refresh(row)
    return _serialize_bundle(row)


@router.post("/bundles/{bundle_id}/stage")
async def stage_ota_bundle(
    bundle_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Re-verify artifact digest on disk and stage install marker before activation."""
    require_owner(user)
    row = await _get_bundle_for_tenant(session, user.tenant_id, bundle_id)

    try:
        OTAStateMachine.assert_valid_transition(
            row.status,
            "installed_staged",
            artifact_verified=bool(row.artifact_verified),
        )
    except OTAStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if not row.artifact_path or not row.artifact_sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Verified OTA artifact is missing from bundle metadata",
        )

    tenant_dir, bundle_dir = _bundle_staging_dir(user.tenant_id, row.bundle_id)
    durable_job = await record_durable_job_transition(
        session,
        tenant_id=user.tenant_id,
        job_type="fleet.ota_stage",
        resource_type="fleet_ota_bundle",
        resource_id=row.bundle_id,
        status="running",
        payload={
            "bundle_id": row.bundle_id,
            "ota_sequence": row.ota_sequence,
            "target_version": row.target_version,
        },
        detail={"bundle_id": row.bundle_id, "stage": "verifying_artifact"},
        increment_attempts=True,
    )
    try:
        matched, actual_sha256, size_bytes = verify_ota_artifact(
            Path(row.artifact_path),
            row.artifact_sha256,
            max_bytes=_max_artifact_bytes(),
            allowed_root=tenant_dir,
        )
    except OTAVerificationError as exc:
        row.artifact_verified = False
        row.status = "failed"
        await record_durable_job_transition(
            session,
            tenant_id=user.tenant_id,
            job_type="fleet.ota_stage",
            resource_type="fleet_ota_bundle",
            resource_id=row.bundle_id,
            status="failed",
            detail={"code": "artifact_integrity_check_failed", "error": str(exc)},
            last_error=str(exc),
            job=durable_job,
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "artifact_integrity_check_failed", "error": str(exc)},
        ) from exc

    if not matched:
        row.artifact_verified = False
        row.status = "failed"
        await record_durable_job_transition(
            session,
            tenant_id=user.tenant_id,
            job_type="fleet.ota_stage",
            resource_type="fleet_ota_bundle",
            resource_id=row.bundle_id,
            status="failed",
            detail={
                "code": "artifact_sha256_mismatch",
                "expected_sha256": row.artifact_sha256,
                "actual_sha256": actual_sha256,
            },
            last_error="artifact_sha256_mismatch",
            job=durable_job,
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "artifact_sha256_mismatch",
                "expected_sha256": row.artifact_sha256,
                "actual_sha256": actual_sha256,
            },
        )

    now = _utcnow()
    marker_path = bundle_dir / "staged_install.json"
    marker_tmp = bundle_dir / ".staged_install.json.tmp"
    marker_payload = {
        "bundle_id": row.bundle_id,
        "ota_sequence": row.ota_sequence,
        "target_version": row.target_version,
        "manifest_sha256": row.manifest_sha256,
        "artifact_sha256": actual_sha256,
        "artifact_size_bytes": size_bytes,
        "staged_at": now.isoformat(),
    }
    marker_tmp.write_text(json.dumps(marker_payload, sort_keys=True, indent=2), encoding="utf-8")
    os.replace(marker_tmp, marker_path)

    row.artifact_size_bytes = size_bytes
    row.staged_at = now
    row.status = "installed_staged"
    await record_durable_job_transition(
        session,
        tenant_id=user.tenant_id,
        job_type="fleet.ota_stage",
        resource_type="fleet_ota_bundle",
        resource_id=row.bundle_id,
        status="completed",
        detail={
            "bundle_id": row.bundle_id,
            "ota_sequence": row.ota_sequence,
            "target_version": row.target_version,
            "artifact_sha256": actual_sha256,
            "artifact_size_bytes": size_bytes,
            "verified": True,
        },
        job=durable_job,
    )
    await session.commit()
    await session.refresh(row)
    op_result = OperationResult(
        status="completed",
        message="OTA bundle artifact verified and staged",
        job_id=durable_job.id,
        resource_type="fleet_ota_bundle",
        resource_id=row.bundle_id,
        verified=True,
        details={
            "ota_sequence": row.ota_sequence,
            "target_version": row.target_version,
            "artifact_sha256": actual_sha256,
            "artifact_size_bytes": size_bytes,
        },
    )
    return {
        **_serialize_bundle(row),
        "job_id": durable_job.id,
        "operation": op_result.model_dump(),
    }


@router.post("/bundles/{bundle_id}/activate")
async def activate_ota_bundle(
    bundle_id: str,
    body: OTAActivateRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Activate a staged OTA bundle into canary_active after verifying health gate & anti-rollback state."""
    require_owner(user)
    row = await _get_bundle_for_tenant(session, user.tenant_id, bundle_id)

    # First check structural state & artifact verification preconditions -> 409 if not staged/verified.
    try:
        OTAStateMachine.assert_valid_transition(
            row.status,
            "canary_active",
            artifact_verified=bool(row.artifact_verified),
            health_gate_passed=True,
        )
    except OTAStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    req = body or OTAActivateRequest()
    gate_ok, gate_details = evaluate_health_gate(
        health_ok=req.health_ok,
        error_rate_pct=req.error_rate_pct,
        crash_count=req.crash_count,
        max_error_rate_pct=req.max_error_rate_pct,
        checks=req.checks,
    )
    row.health_gate_json = json.dumps(gate_details, sort_keys=True)

    if not gate_ok:
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "ota_health_gate_failed", **gate_details},
        )

    # Re-verify staged artifact integrity before switching active slot
    if not row.artifact_path or not row.artifact_sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Staged OTA artifact path missing",
        )
    tenant_dir, _ = _bundle_staging_dir(user.tenant_id, row.bundle_id)
    try:
        matched, actual_sha256, _ = verify_ota_artifact(
            Path(row.artifact_path),
            row.artifact_sha256,
            max_bytes=_max_artifact_bytes(),
            allowed_root=tenant_dir,
        )
    except OTAVerificationError as exc:
        row.artifact_verified = False
        row.status = "failed"
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "artifact_integrity_check_failed", "error": str(exc)},
        ) from exc
    if not matched:
        row.artifact_verified = False
        row.status = "failed"
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "artifact_sha256_mismatch",
                "expected_sha256": row.artifact_sha256,
                "actual_sha256": actual_sha256,
            },
        )

    now = _utcnow()
    state = await _get_or_create_anti_rollback_state(session, user.tenant_id)
    old_active = state.active_bundle_id
    state.previous_bundle_id = old_active
    state.active_bundle_id = row.id
    state.active_sequence = int(row.ota_sequence)
    state.highest_verified_sequence = max(
        int(state.highest_verified_sequence or 0),
        int(row.ota_sequence),
    )
    state.updated_at = now

    row.status = "canary_active"
    row.activated_at = now

    await global_merkle_engine.append_block(
        session,
        tenant_id=user.tenant_id,
        action="ota.activated",
        payload={
            "bundle_id": row.bundle_id,
            "bundle_db_id": row.id,
            "ota_sequence": row.ota_sequence,
            "target_version": row.target_version,
            "artifact_sha256": row.artifact_sha256,
            "previous_bundle_id": old_active,
            "highest_verified_sequence": state.highest_verified_sequence,
            "health_gate": gate_details,
        },
        actor_id=user.id,
        commit=False,
    )
    await session.commit()
    await session.refresh(row)

    return {
        **_serialize_bundle(row),
        "active_bundle_id": state.active_bundle_id,
        "previous_bundle_id": state.previous_bundle_id,
        "active_sequence": state.active_sequence,
        "highest_verified_sequence": state.highest_verified_sequence,
    }


@router.post("/bundles/{bundle_id}/canary-report")
async def report_canary_health(
    bundle_id: str,
    body: CanaryReportRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Promote healthy canary_active bundle to rolled_out or automatically roll back unhealthy cohort."""
    require_owner(user)
    row = await _get_bundle_for_tenant(session, user.tenant_id, bundle_id)

    if row.status != "canary_active" or not row.artifact_verified:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Canary report requires bundle in 'canary_active' with verified artifact "
                f"(current status={row.status!r}, artifact_verified={bool(row.artifact_verified)})"
            ),
        )

    outcome = evaluate_canary_rollout(
        healthy_nodes=body.healthy_nodes,
        total_nodes=body.total_nodes,
        crash_rate=body.crash_rate,
    )
    gate_ok, gate_details = evaluate_health_gate(
        health_ok=(outcome == "rolled_out"),
        error_rate_pct=body.crash_rate * 100.0,
        crash_count=max(0, body.total_nodes - body.healthy_nodes),
        checks={
            "healthy_nodes": body.healthy_nodes,
            "total_nodes": body.total_nodes,
            "crash_rate": body.crash_rate,
        },
    )

    try:
        OTAStateMachine.assert_valid_transition(
            row.status,
            outcome,
            artifact_verified=bool(row.artifact_verified),
            health_gate_passed=(outcome == "rolled_out" and gate_ok),
        )
    except OTAStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if outcome == "rolled_out":
        row.status = "rolled_out"
        row.health_gate_json = json.dumps(gate_details, sort_keys=True)
        state = await _get_or_create_anti_rollback_state(session, user.tenant_id)
        state.highest_verified_sequence = max(
            int(state.highest_verified_sequence or 0),
            int(row.ota_sequence),
        )
        state.updated_at = _utcnow()
        await global_merkle_engine.append_block(
            session,
            tenant_id=user.tenant_id,
            action="ota.rolled_out",
            payload={
                "bundle_id": row.bundle_id,
                "bundle_db_id": row.id,
                "ota_sequence": row.ota_sequence,
                "target_version": row.target_version,
                "healthy_nodes": body.healthy_nodes,
                "total_nodes": body.total_nodes,
                "crash_rate": body.crash_rate,
                "highest_verified_sequence": state.highest_verified_sequence,
            },
            actor_id=user.id,
            commit=False,
        )
    else:
        state = await _execute_rollback(
            session,
            row,
            user,
            reason="canary_health_failed",
            details={
                "healthy_nodes": body.healthy_nodes,
                "total_nodes": body.total_nodes,
                "crash_rate": body.crash_rate,
            },
            gate_details=gate_details,
        )

    await session.commit()
    await session.refresh(row)
    return {
        **_serialize_bundle(row),
        "active_bundle_id": state.active_bundle_id,
        "previous_bundle_id": state.previous_bundle_id,
        "active_sequence": state.active_sequence,
        "highest_verified_sequence": state.highest_verified_sequence,
    }


@router.post("/bundles/{bundle_id}/rollback")
async def rollback_ota_bundle(
    bundle_id: str,
    body: OTARollbackRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Explicit operator-triggered rollback restoring previous active bundle while preserving anti-rollback watermark."""
    require_owner(user)
    row = await _get_bundle_for_tenant(session, user.tenant_id, bundle_id)

    try:
        OTAStateMachine.assert_valid_transition(
            row.status,
            "rolled_back",
            artifact_verified=bool(row.artifact_verified),
        )
    except OTAStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    req = body or OTARollbackRequest()
    state = await _execute_rollback(
        session,
        row,
        user,
        reason=req.reason,
        details={"triggered_by": "operator"},
    )
    await session.commit()
    await session.refresh(row)
    return {
        **_serialize_bundle(row),
        "active_bundle_id": state.active_bundle_id,
        "previous_bundle_id": state.previous_bundle_id,
        "active_sequence": state.active_sequence,
        "highest_verified_sequence": state.highest_verified_sequence,
    }


@router.get("/bundles")
async def list_ota_bundles(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_owner_or_admin(user)
    rows = (
        await session.execute(
            select(FleetOTABundle)
            .where(FleetOTABundle.tenant_id == user.tenant_id)
            .order_by(FleetOTABundle.ota_sequence.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return {"bundles": [_serialize_bundle(r) for r in rows]}
