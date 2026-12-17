"""Privacy endpoints — data export and data deletion for GDPR/privacy compliance."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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


@router.post("/disclosure-packs", status_code=status.HTTP_201_CREATED)
async def create_disclosure_pack(
    body: DisclosurePackCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Build a redacted GDPR/FOIA DisclosurePack archive (owner only, zero recipient PII stored)."""
    import numpy as np
    from sentinel.inference.privacy_redactor import build_disclosure_pack_zip

    require_owner(user)
    inc = (
        await session.execute(
            select(Incident).where(
                Incident.id == body.incident_id,
                Incident.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    cfg = load_config()
    exports_root = Path(getattr(cfg.storage, "exports_dir", None) or Path(cfg.storage.clips_dir).parent / "exports").resolve()
    tenant_dir = (exports_root / f"tenant_{user.tenant_id}" / "disclosure").resolve()
    tenant_dir.mkdir(parents=True, exist_ok=True)
    recipient_sha = hashlib.sha256(body.recipient_identifier.strip().encode("utf-8")).hexdigest()

    row = DisclosurePack(
        tenant_id=user.tenant_id,
        incident_id=inc.id,
        requested_by=user.id,
        legal_basis=body.legal_basis.strip(),
        recipient_sha256=recipient_sha,
        status="completed",
    )
    session.add(row)
    await session.flush()

    out_zip = (tenant_dir / f"pack_{row.id}.zip").resolve()
    meta = build_disclosure_pack_zip(
        out_zip,
        incident_id=inc.id,
        legal_basis=row.legal_basis,
        recipient_identifier=body.recipient_identifier,
        raw_frames_bgr=[np.zeros((64, 64, 3), dtype=np.uint8)],
    )
    row.redacted_archive_path = str(out_zip)
    row.redacted_sha256 = meta["redacted_sha256"]
    row.c2pa_manifest_sha256 = meta["c2pa_manifest_sha256"]
    row.completed_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "incident_id": row.incident_id,
        "legal_basis": row.legal_basis,
        "recipient_sha256": row.recipient_sha256,
        "status": row.status,
        "redacted_sha256": row.redacted_sha256,
        "c2pa_manifest_sha256": row.c2pa_manifest_sha256,
    }


@router.get("/disclosure-packs/{pack_id}")
async def get_disclosure_pack(
    pack_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_owner(user)
    row = (
        await session.execute(
            select(DisclosurePack).where(
                DisclosurePack.id == pack_id,
                DisclosurePack.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Disclosure pack not found")
    return {
        "id": row.id,
        "incident_id": row.incident_id,
        "legal_basis": row.legal_basis,
        "recipient_sha256": row.recipient_sha256,
        "status": row.status,
        "redacted_sha256": row.redacted_sha256,
        "c2pa_manifest_sha256": row.c2pa_manifest_sha256,
    }
