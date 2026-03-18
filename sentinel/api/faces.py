"""Face recognition API — manage known faces, search recognition logs."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.face import FaceRecognitionLog, KnownFace
from sentinel.models.user import User

router = APIRouter(prefix="/api/faces", tags=["faces"])


# --- Schemas ---

class KnownFaceCreate(BaseModel):
    name: str
    label: str = "employee"  # employee, vip, banned, visitor
    embedding_b64: str  # base64-encoded face embedding from client-side detection
    thumbnail_path: str | None = None
    alert_on_sight: bool = False
    notes: str | None = None


class KnownFaceUpdate(BaseModel):
    name: str | None = None
    label: str | None = None
    alert_on_sight: bool | None = None
    notes: str | None = None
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

    try:
        embedding_bytes = base64.b64decode(body.embedding_b64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 embedding data")

    face = KnownFace(
        tenant_id=user.tenant_id,
        name=body.name.strip(),
        label=body.label,
        embedding=embedding_bytes,
        thumbnail_path=body.thumbnail_path,
        alert_on_sight=body.alert_on_sight,
        notes=body.notes,
    )
    session.add(face)
    await session.commit()
    await session.refresh(face)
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
    await session.delete(face)
    await session.commit()


# --- Recognition Log ---

@router.get("/log", response_model=list[FaceLogResponse])
async def list_recognition_log(
    camera_id: int | None = Query(None),
    recognized_only: bool = Query(False),
    name: str | None = Query(None),
    hours: int = Query(24, le=168),
    limit: int = Query(100, le=500),
    offset: int = Query(0),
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
    from sentinel.services.face_recognition import is_available
    return {
        "available": is_available(),
        "model": "insightface/buffalo_s",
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
        "thumbnail_path": face.thumbnail_path,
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
        "thumbnail_path": log.thumbnail_path,
        "is_recognized": log.is_recognized,
        "created_at": log.created_at.isoformat() if log.created_at else "",
    }
