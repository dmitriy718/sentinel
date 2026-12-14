"""Face recognition API — manage known faces, search recognition logs."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_ready_capability,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.models.face import FaceRecognitionLog, KnownFace
from sentinel.models.user import User

face_recognition_capability = require_ready_capability("face_recognition")

logger = logging.getLogger("sentinel.api.faces")

router = APIRouter(
    prefix="/api/faces",
    tags=["faces"],
    dependencies=[Depends(face_recognition_capability)],
)


# --- Schemas ---

class KnownFaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    label: str = "employee"  # employee, vip, banned, visitor
    image_b64: str = Field(min_length=4, max_length=7_100_000)
    alert_on_sight: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class KnownFaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    label: str | None = None
    alert_on_sight: bool | None = None
    notes: str | None = Field(default=None, max_length=1000)
    is_active: bool | None = None


class KnownFaceResponse(BaseModel):
    id: int
    name: str
    label: str
    thumbnail_path: str | None
    alert_on_sight: bool
    notes: str | None
    is_active: bool
    created_at: str
    updated_at: str

    model_config = ConfigDict(from_attributes=True)


class FaceLogResponse(BaseModel):
    id: int
    camera_id: int
    known_face_id: int | None
    matched_name: str | None
    matched_label: str | None
    confidence: float
    thumbnail_path: str | None
    is_recognized: bool
    created_at: str

    model_config = ConfigDict(from_attributes=True)


class FaceStatsResponse(BaseModel):
    total_known_faces: int
    active_faces: int
    banned_faces: int
    detections_today: int
    recognized_today: int
    unknown_today: int


VALID_LABELS = {"employee", "vip", "banned", "visitor", "unknown"}


# --- Known Faces CRUD ---

@router.post("/known", response_model=KnownFaceResponse, status_code=status.HTTP_201_CREATED)
async def create_known_face(
    body: KnownFaceCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Register a new face in the recognition database."""
    require_write_access(user)

    if body.label not in VALID_LABELS:
        raise HTTPException(
            status_code=400,
            detail=f"Label must be one of: {', '.join(sorted(VALID_LABELS))}",
        )

    encoded = body.image_b64
    if encoded.startswith("data:"):
        try:
            header, encoded = encoded.split(",", 1)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid image data URI") from exc
        if not header.startswith("data:image/") or ";base64" not in header:
            raise HTTPException(status_code=400, detail="Only base64 image data is accepted")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 image data") from exc
    if len(image_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Enrollment photo must be 5 MB or smaller")

    from sentinel.services.face_recognition import (
        FaceEnrollmentError,
        FaceModelUnavailable,
        enroll_face_image,
    )

    config = load_config()
    try:
        embedding_bytes, thumbnail_bytes = await asyncio.to_thread(
            enroll_face_image, image_bytes, config
        )
    except FaceModelUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except FaceEnrollmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    face = KnownFace(
        tenant_id=user.tenant_id,
        name=body.name.strip(),
        label=body.label,
        embedding=embedding_bytes,
        alert_on_sight=body.alert_on_sight,
        notes=body.notes.strip() if body.notes else None,
    )
    session.add(face)
    thumbnail_path: Path | None = None
    try:
        await session.flush()
        # Enrollment images are not footage. They live outside clip storage,
        # which is read-only to the API process.
        thumbnail_dir = _faces_root(config.storage.clips_dir) / str(user.tenant_id)
        thumbnail_dir.mkdir(parents=True, exist_ok=True)
        thumbnail_path = thumbnail_dir / f"{face.id}_{uuid.uuid4().hex}.jpg"
        temp_path = thumbnail_path.with_suffix(".tmp")
        await asyncio.to_thread(temp_path.write_bytes, thumbnail_bytes)
        await asyncio.to_thread(os.replace, temp_path, thumbnail_path)
        face.thumbnail_path = str(thumbnail_path)
        await session.commit()
        await session.refresh(face)
    except Exception:
        await session.rollback()
        if thumbnail_path is not None:
            thumbnail_path.unlink(missing_ok=True)
        raise
    return _face_to_response(face)


@router.get("/known", response_model=list[KnownFaceResponse])
async def list_known_faces(
    label: str | None = Query(None),
    active_only: bool = Query(True),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List registered faces."""
    query = select(KnownFace).where(KnownFace.tenant_id == user.tenant_id)
    if label is not None:
        query = query.where(KnownFace.label == label)
    if active_only:
        query = query.where(KnownFace.is_active.is_(True))
    query = query.order_by(KnownFace.name)

    result = await session.execute(query)
    return [_face_to_response(f) for f in result.scalars().all()]


@router.get("/known/{face_id}", response_model=KnownFaceResponse)
async def get_known_face(
    face_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    face = await _get_face(face_id, user.tenant_id, session)
    return _face_to_response(face)


@router.patch("/known/{face_id}", response_model=KnownFaceResponse)
async def update_known_face(
    face_id: int,
    body: KnownFaceUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    face = await _get_face(face_id, user.tenant_id, session)

    if body.name is not None:
        face.name = body.name.strip()
    if body.label is not None:
        if body.label not in VALID_LABELS:
            raise HTTPException(status_code=400, detail=f"Invalid label: {body.label}")
        face.label = body.label
    if body.alert_on_sight is not None:
        face.alert_on_sight = body.alert_on_sight
    if body.notes is not None:
        face.notes = body.notes
    if body.is_active is not None:
        face.is_active = body.is_active

    await session.commit()
    await session.refresh(face)
    return _face_to_response(face)


@router.delete("/known/{face_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_known_face(
    face_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    face = await _get_face(face_id, user.tenant_id, session)
    thumbnail_path = face.thumbnail_path
    await session.delete(face)
    await session.commit()
    if thumbnail_path:
        await asyncio.to_thread(_delete_managed_thumbnail, thumbnail_path)


@router.get("/media/{record_type}/{record_id}", response_class=FileResponse)
async def get_face_media(
    record_type: str,
    record_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Serve biometric thumbnails only after tenant authorization."""
    if record_type == "known":
        record = await _get_face(record_id, user.tenant_id, session)
    elif record_type == "log":
        result = await session.execute(
            select(FaceRecognitionLog).where(
                FaceRecognitionLog.id == record_id,
                FaceRecognitionLog.tenant_id == user.tenant_id,
            )
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise HTTPException(status_code=404, detail="Face event not found")
    else:
        raise HTTPException(status_code=404, detail="Face media not found")

    selected = record.thumbnail_path
    if not selected:
        raise HTTPException(status_code=404, detail="Face thumbnail not found")
    clips_dir = load_config().storage.clips_dir
    roots = (Path(clips_dir).resolve(), _faces_root(clips_dir))
    resolved = Path(selected).resolve()
    if not any(resolved.is_relative_to(root) for root in roots) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Face thumbnail not found")
    return FileResponse(resolved, media_type="image/jpeg")


# --- Recognition Log ---

@router.get("/log", response_model=list[FaceLogResponse])
async def list_recognition_log(
    camera_id: int | None = Query(None),
    recognized_only: bool = Query(False),
    name: str | None = Query(None),
    hours: int = Query(24, ge=1, le=168),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List face recognition events."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(FaceRecognitionLog).where(
        FaceRecognitionLog.tenant_id == user.tenant_id,
        FaceRecognitionLog.created_at >= cutoff,
    )

    if camera_id is not None:
        query = query.where(FaceRecognitionLog.camera_id == camera_id)
    if recognized_only:
        query = query.where(FaceRecognitionLog.is_recognized.is_(True))
    if name is not None:
        query = query.where(FaceRecognitionLog.matched_name.contains(name))

    query = query.order_by(FaceRecognitionLog.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(query)

    return [_log_to_response(log) for log in result.scalars().all()]


# --- Stats ---

@router.get("/stats", response_model=FaceStatsResponse)
async def get_face_stats(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get facial recognition statistics."""
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    # Known faces counts
    total_result = await session.execute(
        select(func.count(KnownFace.id)).where(KnownFace.tenant_id == user.tenant_id)
    )
    active_result = await session.execute(
        select(func.count(KnownFace.id)).where(
            KnownFace.tenant_id == user.tenant_id,
            KnownFace.is_active.is_(True),
        )
    )
    banned_result = await session.execute(
        select(func.count(KnownFace.id)).where(
            KnownFace.tenant_id == user.tenant_id,
            KnownFace.label == "banned",
            KnownFace.is_active.is_(True),
        )
    )

    # Today's detections
    detections_result = await session.execute(
        select(func.count(FaceRecognitionLog.id)).where(
            FaceRecognitionLog.tenant_id == user.tenant_id,
            FaceRecognitionLog.created_at >= today_start,
        )
    )
    recognized_result = await session.execute(
        select(func.count(FaceRecognitionLog.id)).where(
            FaceRecognitionLog.tenant_id == user.tenant_id,
            FaceRecognitionLog.created_at >= today_start,
            FaceRecognitionLog.is_recognized.is_(True),
        )
    )
    unknown_result = await session.execute(
        select(func.count(FaceRecognitionLog.id)).where(
            FaceRecognitionLog.tenant_id == user.tenant_id,
            FaceRecognitionLog.created_at >= today_start,
            FaceRecognitionLog.is_recognized.is_(False),
        )
    )

    return FaceStatsResponse(
        total_known_faces=total_result.scalar() or 0,
        active_faces=active_result.scalar() or 0,
        banned_faces=banned_result.scalar() or 0,
        detections_today=detections_result.scalar() or 0,
        recognized_today=recognized_result.scalar() or 0,
        unknown_today=unknown_result.scalar() or 0,
    )


# --- Status ---

@router.get("/status")
async def face_recognition_status(
    user: User = Depends(get_current_user),
):
    """Check if facial recognition is available."""
    from sentinel.services.face_recognition import model_status

    current = model_status(load_config())
    return {
        **current,
        "embedding_dim": 512,
        "match_threshold": 0.6,
    }


# --- Helpers ---

async def _get_face(
    face_id: int, tenant_id: int, session: AsyncSession
) -> KnownFace:
    result = await session.execute(
        select(KnownFace).where(
            KnownFace.id == face_id,
            KnownFace.tenant_id == tenant_id,
        )
    )
    face = result.scalar_one_or_none()
    if face is None:
        raise HTTPException(status_code=404, detail="Face not found")
    return face


def _face_to_response(face: KnownFace) -> dict:
    return {
        "id": face.id,
        "name": face.name,
        "label": face.label,
        "thumbnail_path": (
            f"/api/faces/media/known/{face.id}" if face.thumbnail_path else None
        ),
        "alert_on_sight": face.alert_on_sight,
        "notes": face.notes,
        "is_active": face.is_active,
        "created_at": face.created_at.isoformat() if face.created_at else "",
        "updated_at": face.updated_at.isoformat() if face.updated_at else "",
    }


def _log_to_response(log: FaceRecognitionLog) -> dict:
    return {
        "id": log.id,
        "camera_id": log.camera_id,
        "known_face_id": log.known_face_id,
        "matched_name": log.matched_name,
        "matched_label": log.matched_label,
        "confidence": log.confidence,
        "thumbnail_path": (
            f"/api/faces/media/log/{log.id}" if log.thumbnail_path else None
        ),
        "is_recognized": log.is_recognized,
        "created_at": log.created_at.isoformat() if log.created_at else "",
    }


def _faces_root(clips_dir: str) -> Path:
    """Face enrollment storage, a sibling of clip storage (not footage)."""
    return Path(clips_dir).resolve().parent / "faces"


def _delete_managed_thumbnail(selected: str) -> None:
    clips_dir = load_config().storage.clips_dir
    resolved = Path(selected).resolve()
    if resolved.is_relative_to(_faces_root(clips_dir)):
        resolved.unlink(missing_ok=True)
        return
    # Legacy enrollment images under clip storage. The API cannot write clip
    # storage in hardened deployments; leave the file rather than fail.
    if resolved.is_relative_to(Path(clips_dir).resolve()) and "faces" in resolved.parts:
        try:
            resolved.unlink(missing_ok=True)
        except OSError:
            logger.warning("Legacy face thumbnail left in read-only clip storage")
