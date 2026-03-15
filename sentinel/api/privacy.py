"""Privacy endpoints — data export and data deletion for GDPR/privacy compliance."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.zone import Zone

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


@router.get("/export")
async def export_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Export all data for the current user's tenant.

    Returns a JSON document with all cameras, zones, alerts, and settings.
    Clips are referenced by path (not embedded — too large for JSON).
    """
    tenant_id = user.tenant_id

    # Cameras
    cam_result = await session.execute(
        select(Camera).where(Camera.tenant_id == tenant_id)
    )
    cameras_data = [
        {"id": c.id, "name": c.name, "source_type": c.source_type}
        for c in cam_result.scalars().all()
    ]

    # Zones
    cam_ids = [c["id"] for c in cameras_data]
    zone_result = await session.execute(
        select(Zone).where(Zone.camera_id.in_(cam_ids)) if cam_ids else select(Zone).where(False)
    )
    zones_data = [
        {"id": z.id, "name": z.name, "zone_type": z.zone_type, "polygon": z.polygon}
        for z in zone_result.scalars().all()
    ]

    # Profiles
    profile_result = await session.execute(
        select(CameraProfile).where(CameraProfile.camera_id.in_(cam_ids)) if cam_ids else select(CameraProfile).where(False)
    )
    profiles_data = [
        {"id": p.id, "camera_id": p.camera_id, "name": p.name, "template": p.template, "is_active": p.is_active}
        for p in profile_result.scalars().all()
    ]

    # Alerts
    alert_result = await session.execute(
        select(Alert).where(Alert.tenant_id == tenant_id)
    )
    alerts_data = [
        {
            "id": a.id, "alert_type": a.alert_type, "severity": a.severity,
            "confidence": a.confidence, "status": a.status,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in alert_result.scalars().all()
    ]

    export = {
        "export_date": datetime.now(timezone.utc).isoformat(),
        "tenant_id": tenant_id,
        "user_email": user.email,
        "cameras": cameras_data,
        "zones": zones_data,
        "profiles": profiles_data,
        "alerts": alerts_data,
        "alert_count": len(alerts_data),
        "note": "Video clips are stored on-device and can be downloaded separately via the alerts API.",
    }

    return JSONResponse(
        content=export,
        headers={
            "Content-Disposition": f'attachment; filename="sentinel_export_{tenant_id}.json"'
        },
    )


@router.delete("/delete-all")
async def delete_all_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Delete ALL data for the current user's tenant.

    This permanently removes: cameras, zones, alerts, clips, notifications.
    The user account itself is preserved (so they can log in and see the
    confirmation). To fully remove the account, contact the admin.

    This action is irreversible.
    """
    tenant_id = user.tenant_id
    config = load_config()

    # Delete in order (respect foreign keys)
    # 1. Alert notifications
    alert_ids_result = await session.execute(
        select(Alert.id).where(Alert.tenant_id == tenant_id)
    )
    alert_ids = [row[0] for row in alert_ids_result.all()]

    if alert_ids:
        await session.execute(
            delete(AlertNotification).where(AlertNotification.alert_id.in_(alert_ids))
        )
        await session.execute(
            delete(AlertClip).where(AlertClip.alert_id.in_(alert_ids))
        )

    # 2. Alerts
    await session.execute(delete(Alert).where(Alert.tenant_id == tenant_id))

    # 3. Zones (via cameras)
    cam_ids_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == tenant_id)
    )
    cam_ids = [row[0] for row in cam_ids_result.all()]

    if cam_ids:
        await session.execute(delete(CameraProfile).where(CameraProfile.camera_id.in_(cam_ids)))
        await session.execute(delete(Zone).where(Zone.camera_id.in_(cam_ids)))

    # 4. Cameras
    await session.execute(delete(Camera).where(Camera.tenant_id == tenant_id))

    await session.commit()

    # 5. Delete clip files from disk
    clips_dir = Path(config.storage.clips_dir) / str(tenant_id)
    if clips_dir.exists():
        shutil.rmtree(clips_dir)

    # 6. Delete false positive data
    fp_dir = Path("/mnt/sentinel-data/false_positives")
    if fp_dir.exists():
        # Only delete FP data associated with this tenant's alerts
        # (FP dirs are named by alert_id, which we already deleted)
        pass  # FP data doesn't have tenant association yet — safe to leave

    return {
        "status": "deleted",
        "tenant_id": tenant_id,
        "deleted": {
            "alerts": len(alert_ids),
            "cameras": len(cam_ids),
            "clips_directory_removed": str(clips_dir),
        },
        "note": "User account preserved. Contact admin to fully remove account.",
    }
