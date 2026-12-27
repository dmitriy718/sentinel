"""Privacy endpoints — data export and data deletion for GDPR/privacy compliance."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.contracts import OperationResult, record_durable_job_transition
from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.config import load_config
from sentinel.footage.changes import change_request_response, create_change_request
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit import AuditLog
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.utils.audit import log_audit
from sentinel.utils.tenant_scope import get_tenant_entity

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


@router.get("/export")
async def export_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream a comprehensive tenant export with bounded server memory.

    Tenant-wide data (every user, the audit log, biometric records) is exported
    to owners only.
    """
    if user.role != "owner" or not user.is_active:
        raise HTTPException(status_code=403, detail="Only tenant owners can export tenant data")
    tenant_id = user.tenant_id
    await log_audit(
        session,
        tenant_id,
        user.id,
        action="privacy.export",
        resource_type="tenant",
        resource_id=str(tenant_id),
    )
    await session.commit()
    queries = {
        "tenant": select(Tenant).where(Tenant.id == tenant_id),
        "users": select(User).where(User.tenant_id == tenant_id),
        "auth_sessions": (
            select(AuthSession)
            .join(User, User.id == AuthSession.user_id)
            .where(User.tenant_id == tenant_id)
        ),
        "cameras": select(Camera).where(Camera.tenant_id == tenant_id),
        "profiles": (
            select(CameraProfile)
            .join(Camera, Camera.id == CameraProfile.camera_id)
            .where(Camera.tenant_id == tenant_id)
        ),
        "zones": (
            select(Zone)
            .join(Camera, Camera.id == Zone.camera_id)
            .where(Camera.tenant_id == tenant_id)
        ),
        "alerts": select(Alert).where(Alert.tenant_id == tenant_id),
        "alert_clips": (
            select(AlertClip)
            .join(Alert, Alert.id == AlertClip.alert_id)
            .where(Alert.tenant_id == tenant_id)
        ),
        "alert_notifications": (
            select(AlertNotification)
            .join(Alert, Alert.id == AlertNotification.alert_id)
            .where(Alert.tenant_id == tenant_id)
        ),
        "incidents": select(Incident).where(Incident.tenant_id == tenant_id),
        "incident_alerts": (
            select(IncidentAlert)
            .join(Incident, Incident.id == IncidentAlert.incident_id)
            .where(Incident.tenant_id == tenant_id)
        ),
        "face_logs": select(FaceRecognitionLog).where(
            FaceRecognitionLog.tenant_id == tenant_id
        ),
        "known_faces": select(KnownFace).where(KnownFace.tenant_id == tenant_id),
        "known_face_samples": select(KnownFaceSample).where(KnownFaceSample.tenant_id == tenant_id),
        "face_releases": select(FaceRelease).where(FaceRelease.tenant_id == tenant_id),
        "face_suppression_templates": select(FaceSuppressionTemplate).where(
            FaceSuppressionTemplate.tenant_id == tenant_id
        ),
        "face_settings": select(FaceSettings).where(FaceSettings.tenant_id == tenant_id),
        "sites": select(Site).where(Site.tenant_id == tenant_id),
        "frame_embeddings": select(FrameEmbedding).where(
            FrameEmbedding.tenant_id == tenant_id
        ),
        "heatmaps": select(HeatmapData).where(
            HeatmapData.tenant_id == tenant_id
        ),
        "plate_reads": select(PlateRead).where(PlateRead.tenant_id == tenant_id),
        "vehicles_of_interest": select(VehicleOfInterest).where(
            VehicleOfInterest.tenant_id == tenant_id
        ),
        "schedules": select(ProfileSchedule).where(
            ProfileSchedule.tenant_id == tenant_id
        ),
        "hotkeys": select(HotkeyBinding).where(
            HotkeyBinding.tenant_id == tenant_id
        ),
        "audit_log": select(AuditLog).where(AuditLog.tenant_id == tenant_id),
        "webhooks": select(Webhook).where(Webhook.tenant_id == tenant_id),
        "webhook_deliveries": select(WebhookDelivery).where(
            WebhookDelivery.tenant_id == tenant_id
        ),
    }

    async def generate():
        header = {
            "export_date": datetime.now(timezone.utc).isoformat(),
            "tenant_id": tenant_id,
            "user_email": user.email,
            "format": "sentinel-privacy-export-v2",
            "note": (
                "Media is referenced by authenticated on-device metadata and "
                "is not embedded in this JSON export."
            ),
        }
        yield json.dumps(header)[:-1] + ',"data":{'
        first_section = True
        for section, query in queries.items():
            if not first_section:
                yield ","
            first_section = False
            yield json.dumps(section) + ":["
            first_row = True
            result = await session.stream_scalars(
                query.execution_options(yield_per=100)
            )
            async for record in result:
                if not first_row:
                    yield ","
                first_row = False
                yield json.dumps(
                    _privacy_record(record),
                    separators=(",", ":"),
                    default=str,
                )
            yield "]"
        yield "}}"

    return StreamingResponse(
        generate(),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="sentinel_export_{tenant_id}.json"'
            ,
            "Cache-Control": "private, no-store",
        },
    )


def _privacy_record(record) -> dict:
    """Serialize mapped columns while excluding credentials and raw host filesystem paths."""
    hidden = {
        "password_hash",
        "refresh_token_hash",
        "secret",
        "s3_config_encrypted",
        "secret_access_key_enc",
        "mqtt_password_enc",
        "client_secret",
        "encrypted_embedding",
        "source_uri",
        "source_fingerprint",
    }
    host_path_fields = {
        "file_path",
        "thumbnail_path",
        "local_path",
        "clip_path",
        "path",
    }
    data = {}
    for attribute in record.__mapper__.column_attrs:
        key = attribute.key
        if key in hidden:
            data[key] = "[redacted]"
            continue
        value = getattr(record, key)
        if key in host_path_fields:
            if not value:
                data[key] = None
            elif isinstance(value, str) and value.startswith("/api/"):
                data[key] = value
            else:
                data[key] = "[redacted_path]"
        elif key == "notification_prefs":
            data[key] = "[configured]" if value else None
        elif isinstance(value, datetime):
            data[key] = value.isoformat()
        elif isinstance(value, bytes):
            data[key] = f"[binary:{len(value)} bytes]"
        else:
            data[key] = value
    return data


@router.delete("/delete-all", status_code=202)
async def delete_all_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Request deletion of ALL footage and data for the current tenant.

    Footage is evidence: this records an owner dual-control change request.
    With two or more owners a second owner must approve. Sentinel's worker
    performs the irreversible deletion after approval; the audit trail is kept.
    """
    request = await create_change_request(session, user, "tenant.wipe_footage")
    await session.commit()
    return await change_request_response(session, request)


class DisclosurePackCreateRequest(BaseModel):
    incident_id: int
    legal_basis: str = Field(..., min_length=2, max_length=64)
    recipient_identifier: str = Field(..., min_length=2, max_length=256)
    max_frames: int = Field(default=16, ge=1, le=64)
    pixel_block: int = Field(default=16, ge=4, le=128)
    redact_boxes_per_frame: list[list[tuple[int, int, int, int]]] | None = Field(
        default=None, max_length=64
    )
    exempt_boxes_per_frame: list[list[tuple[int, int, int, int]]] | None = Field(
        default=None, max_length=64
    )
    redact_unlisted_faces: bool = True
    full_frame_fallback: bool = False

    @field_validator("redact_boxes_per_frame", "exempt_boxes_per_frame")
    @classmethod
    def validate_frame_box_counts(
        cls, value: list[list[tuple[int, int, int, int]]] | None
    ) -> list[list[tuple[int, int, int, int]]] | None:
        if value is None:
            return None
        for idx, boxes in enumerate(value):
            if len(boxes) > 128:
                raise ValueError(
                    f"Frame {idx} box list must not exceed 128 entries"
                )
        return value


class _DisclosureExportError(RuntimeError):
    """Fail-closed disclosure export error carrying an HTTP status code."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _tenant_disclosure_dir(cfg, tenant_id: int) -> Path:
    exports_root = Path(
        getattr(cfg.storage, "exports_dir", None)
        or Path(cfg.storage.clips_dir).parent / "exports"
    ).resolve()
    return (exports_root / f"tenant_{int(tenant_id)}" / "disclosure").resolve()


def _resolve_confined_disclosure_zip(raw_path: str | None, tenant_dir: Path) -> Path | None:
    """Resolve a disclosure ZIP strictly inside ``tenant_dir``, rejecting symlinks/traversal."""
    if not raw_path:
        return None
    candidate = Path(raw_path)
    try:
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        if not resolved.is_relative_to(tenant_dir):
            return None
        if resolved.suffix.lower() != ".zip":
            return None
        # Reject symlinked intermediate components below tenant_dir.
        cur = candidate
        while cur != cur.parent:
            if cur.is_symlink():
                return None
            try:
                if cur.resolve() == tenant_dir:
                    break
            except OSError:
                return None
            cur = cur.parent
        return resolved
    except OSError:
        return None


def _serialize_disclosure_pack(row: DisclosurePack) -> dict:
    return {
        "id": row.id,
        "incident_id": row.incident_id,
        "legal_basis": row.legal_basis,
        "recipient_sha256": row.recipient_sha256,
        "status": row.status,
        "redacted_sha256": row.redacted_sha256,
        "zip_sha256": row.redacted_sha256,
        "c2pa_manifest_sha256": row.c2pa_manifest_sha256,
        "manifest_sha256": row.c2pa_manifest_sha256,
        "failure_reason": row.failure_reason,
    }


async def _run_live_pack_verification(
    row: DisclosurePack,
    tenant_dir: Path,
    tenant_id: int,
):
    """Verify a stored disclosure pack ZIP against its DB record and appliance RoT."""
    from sentinel.inference.privacy_redactor import (
        DisclosureVerificationReport,
        verify_disclosure_pack_zip,
    )
    from sentinel.security.hardware_rot import global_hardware_rot

    if row.status != "completed" or not row.redacted_archive_path:
        return None, DisclosureVerificationReport(
            valid=False,
            zip_path="",
            pack_id=row.id,
            incident_id=row.incident_id,
            tenant_id=row.tenant_id,
            errors=(f"Disclosure pack is not completed (status={row.status!r})",),
        )

    archive_path = _resolve_confined_disclosure_zip(row.redacted_archive_path, tenant_dir)
    if archive_path is None:
        return None, DisclosureVerificationReport(
            valid=False,
            zip_path="",
            pack_id=row.id,
            incident_id=row.incident_id,
            tenant_id=row.tenant_id,
            errors=("Disclosure pack archive path violates tenant directory confinement",),
        )
    if not archive_path.is_file():
        return archive_path, DisclosureVerificationReport(
            valid=False,
            zip_path=archive_path.name,
            pack_id=row.id,
            incident_id=row.incident_id,
            tenant_id=row.tenant_id,
            errors=("Disclosure pack archive file is missing on disk",),
        )

    report = await asyncio.to_thread(
        verify_disclosure_pack_zip,
        archive_path,
        expected_zip_sha256=row.redacted_sha256,
        expected_manifest_sha256=row.c2pa_manifest_sha256,
        rot=global_hardware_rot,
    )
    extra_errors: list[str] = []
    if report.incident_id is not None and report.incident_id != row.incident_id:
        extra_errors.append(
            f"Manifest incident_id ({report.incident_id}) does not match pack incident_id ({row.incident_id})"
        )
    if report.tenant_id is not None and report.tenant_id != tenant_id:
        extra_errors.append("Manifest tenant_id does not match authenticated tenant")
    if report.pack_id is not None and str(report.pack_id) != str(row.id):
        extra_errors.append(
            f"Manifest pack_id ({report.pack_id}) does not match requested pack_id ({row.id})"
        )
    if extra_errors:
        report = replace(
            report,
            valid=False,
            zip_path=archive_path.name,
            errors=(*report.errors, *extra_errors),
        )
    else:
        report = replace(report, zip_path=archive_path.name)
    return archive_path, report


@router.post("/disclosure-packs", status_code=status.HTTP_201_CREATED)
async def create_disclosure_pack(
    body: DisclosurePackCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Build a verifiable, redacted GDPR/FOIA DisclosurePack archive (owner only, fail-closed)."""
    from sentinel.inference.privacy_redactor import (
        PrivacyRedactor,
        build_disclosure_pack_zip,
        verify_disclosure_pack_zip,
    )
    from sentinel.security.hardware_rot import global_hardware_rot
    from sentinel.services.incident_frames import load_incident_retained_frames

    require_owner(user)
    inc = await get_tenant_entity(session, Incident, body.incident_id, user.tenant_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    cfg = load_config()
    tenant_dir = _tenant_disclosure_dir(cfg, user.tenant_id)
    recipient_sha = hashlib.sha256(body.recipient_identifier.strip().encode("utf-8")).hexdigest()

    # Step 1: persist pending state + durable job record first so failures always leave a truthful audit trail.
    row = DisclosurePack(
        tenant_id=user.tenant_id,
        incident_id=inc.id,
        requested_by=user.id,
        legal_basis=body.legal_basis.strip(),
        recipient_sha256=recipient_sha,
        status="pending",
    )
    session.add(row)
    await session.flush()
    durable_job = await record_durable_job_transition(
        session,
        tenant_id=user.tenant_id,
        job_type="privacy.disclosure_pack",
        resource_type="disclosure_pack",
        resource_id=str(row.id),
        status="running",
        payload={"incident_id": inc.id, "legal_basis": row.legal_basis},
        detail={"incident_id": inc.id, "stage": "exporting"},
        increment_attempts=True,
    )
    await session.commit()
    await session.refresh(row)

    out_zip: Path | None = None
    try:
        retained_frames = await load_incident_retained_frames(
            session,
            inc,
            tenant_id=user.tenant_id,
            max_frames=body.max_frames,
            config=cfg,
        )
        if not retained_frames:
            raise _DisclosureExportError(
                422,
                "No retained incident frames available for disclosure export",
            )

        raw_frames = []
        resolved_redact_boxes: list[list[tuple[int, int, int, int]]] = []
        resolved_exempt_boxes: list[list[tuple[int, int, int, int]]] = []

        for idx, inc_frame in enumerate(retained_frames):
            frame = inc_frame.frame_bgr
            if frame is None or frame.ndim < 2 or frame.shape[0] <= 0 or frame.shape[1] <= 0:
                raise _DisclosureExportError(
                    422,
                    f"Retained incident frame {idx} is invalid",
                )
            h, w = int(frame.shape[0]), int(frame.shape[1])
            req_r_provided = (
                body.redact_boxes_per_frame is not None
                and idx < len(body.redact_boxes_per_frame)
            )
            req_r = list(body.redact_boxes_per_frame[idx]) if req_r_provided else []
            req_e = (
                list(body.exempt_boxes_per_frame[idx])
                if body.exempt_boxes_per_frame is not None
                and idx < len(body.exempt_boxes_per_frame)
                else []
            )
            frame_boxes = req_r if req_r else list(inc_frame.face_boxes or ())
            if not frame_boxes:
                if body.full_frame_fallback:
                    frame_boxes = [(0, 0, w, h)]
                elif not body.redact_unlisted_faces and req_r_provided:
                    frame_boxes = []
                else:
                    raise _DisclosureExportError(
                        422,
                        (
                            f"No redaction boxes or detected faces available for frame {idx}; "
                            "provide redact_boxes_per_frame or enable full_frame_fallback"
                        ),
                    )
            raw_frames.append(frame)
            resolved_redact_boxes.append(frame_boxes)
            resolved_exempt_boxes.append(req_e)

        tenant_dir.mkdir(parents=True, exist_ok=True)
        out_zip = (tenant_dir / f"pack_{row.id}.zip").resolve()
        if not out_zip.is_relative_to(tenant_dir):
            raise _DisclosureExportError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "Resolved disclosure archive path escaped tenant directory",
            )

        redactor = PrivacyRedactor(pixel_block=body.pixel_block)
        meta = await asyncio.to_thread(
            build_disclosure_pack_zip,
            out_zip,
            incident_id=inc.id,
            legal_basis=row.legal_basis,
            recipient_identifier=body.recipient_identifier,
            raw_frames_bgr=raw_frames,
            redact_boxes_per_frame=resolved_redact_boxes,
            exempt_boxes_per_frame=resolved_exempt_boxes,
            redactor=redactor,
            rot=global_hardware_rot,
            pack_id=row.id,
            tenant_id=user.tenant_id,
        )

        # Step 2: independently verify the freshly written archive before marking completed.
        report = await asyncio.to_thread(
            verify_disclosure_pack_zip,
            out_zip,
            expected_zip_sha256=meta["zip_sha256"],
            expected_manifest_sha256=meta["manifest_sha256"],
            rot=global_hardware_rot,
        )
        if not report.valid:
            raise _DisclosureExportError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                f"Disclosure pack failed post-export verification: {'; '.join(report.errors)}",
            )

        row.status = "completed"
        row.redacted_archive_path = str(out_zip)
        row.redacted_sha256 = meta["zip_sha256"]
        row.c2pa_manifest_sha256 = meta["manifest_sha256"]
        row.failure_reason = None
        row.completed_at = datetime.now(timezone.utc)
        await log_audit(
            session,
            user.tenant_id,
            user.id,
            action="privacy.disclosure_pack.created",
            resource_type="disclosure_pack",
            resource_id=str(row.id),
            details={
                "incident_id": inc.id,
                "total_frames": meta["total_frames"],
                "total_redacted_regions": meta["total_redacted_regions"],
            },
        )
        await record_durable_job_transition(
            session,
            tenant_id=user.tenant_id,
            job_type="privacy.disclosure_pack",
            resource_type="disclosure_pack",
            resource_id=str(row.id),
            status="completed",
            detail={
                "incident_id": inc.id,
                "total_frames": meta["total_frames"],
                "total_redacted_regions": meta["total_redacted_regions"],
                "zip_sha256": meta["zip_sha256"],
                "verified": True,
            },
            job=durable_job,
        )
        await session.commit()
        await session.refresh(row)
        resp = _serialize_disclosure_pack(row)
        op_result = OperationResult(
            status="completed",
            message="Disclosure pack exported and verified",
            job_id=durable_job.id,
            resource_type="disclosure_pack",
            resource_id=str(row.id),
            verified=True,
            details={
                "incident_id": inc.id,
                "total_frames": meta["total_frames"],
                "total_redacted_regions": meta["total_redacted_regions"],
            },
        )
        resp.update(
            {
                "job_id": durable_job.id,
                "total_frames": meta["total_frames"],
                "total_redacted_regions": meta["total_redacted_regions"],
                "verified": True,
                "operation": op_result.model_dump(),
            }
        )
        return resp
    except Exception as exc:
        if out_zip is not None:
            try:
                out_zip.unlink(missing_ok=True)
            except OSError:
                pass
        if tenant_dir.is_dir():
            for leftover in tenant_dir.glob(f".pack_{row.id}.zip.*.tmp"):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass
        safe_reason = (
            exc.detail[:250]
            if isinstance(exc, _DisclosureExportError)
            else f"disclosure_export_failed:{type(exc).__name__}"
        )
        row.status = "failed"
        row.failure_reason = safe_reason
        row.redacted_archive_path = None
        row.redacted_sha256 = None
        row.c2pa_manifest_sha256 = None
        row.completed_at = None
        await record_durable_job_transition(
            session,
            tenant_id=user.tenant_id,
            job_type="privacy.disclosure_pack",
            resource_type="disclosure_pack",
            resource_id=str(row.id),
            status="failed",
            detail={"incident_id": inc.id, "error": safe_reason},
            last_error=safe_reason,
            job=durable_job,
        )
        await session.commit()
        if isinstance(exc, _DisclosureExportError):
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Disclosure pack export failed",
        ) from exc


@router.get("/disclosure-packs/{pack_id}")
async def get_disclosure_pack(
    pack_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_owner(user)
    row = await get_tenant_entity(session, DisclosurePack, pack_id, user.tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Disclosure pack not found")
    return _serialize_disclosure_pack(row)


@router.get("/disclosure-packs/{pack_id}/verify")
async def verify_disclosure_pack_endpoint(
    pack_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Run live cryptographic and frame-hash verification on a stored DisclosurePack (owner only)."""
    require_owner(user)
    row = await get_tenant_entity(session, DisclosurePack, pack_id, user.tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Disclosure pack not found")

    cfg = load_config()
    tenant_dir = _tenant_disclosure_dir(cfg, user.tenant_id)
    _, report = await _run_live_pack_verification(row, tenant_dir, user.tenant_id)
    return report.to_dict()


@router.get("/disclosure-packs/{pack_id}/download")
async def download_disclosure_pack(
    pack_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Download a verified DisclosurePack ZIP archive (owner only, refuses tampered/failed packs)."""
    require_owner(user)
    row = await get_tenant_entity(session, DisclosurePack, pack_id, user.tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Disclosure pack not found")
    if row.status != "completed" or not row.redacted_archive_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Disclosure pack is not ready for download (status={row.status})",
        )

    cfg = load_config()
    tenant_dir = _tenant_disclosure_dir(cfg, user.tenant_id)
    archive_path, report = await _run_live_pack_verification(row, tenant_dir, user.tenant_id)
    if archive_path is None or not archive_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Disclosure pack archive file is missing",
        )
    if not report.valid:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Disclosure pack failed integrity verification: {'; '.join(report.errors)}",
        )

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="privacy.disclosure_pack.downloaded",
        resource_type="disclosure_pack",
        resource_id=str(row.id),
    )
    await session.commit()
    return FileResponse(
        path=str(archive_path),
        media_type="application/zip",
        filename=f"disclosure_pack_{row.id}.zip",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
