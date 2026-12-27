"""Multi-Camera Re-Identification (Re-ID) API router."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.patterns.catalog import is_pattern_alert_type
from sentinel.patterns.exclusions import EXCLUDED_DETAIL, ensure_not_pattern_alert
from sentinel.services.reid import (
    global_cross_camera_tracker,
)
from sentinel.utils.audit import log_audit
from sentinel.utils.json_data import validate_json_data

router = APIRouter(prefix="/api/reid", tags=["reid"])

_tenant_topology: dict[int, dict[tuple[int, int], tuple[float, float]]] = {}


async def _require_tenant_camera(
    session: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    res = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    cam = res.scalar_one_or_none()
    if cam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )
    return cam


def _validate_finite_vector(value: list[float]) -> list[float]:
    for idx, x in enumerate(value):
        if not math.isfinite(float(x)):
            raise ValueError(f"feature_vector[{idx}] must be finite")
    return [float(x) for x in value]


class TopologyEdgeRequest(BaseModel):
    from_camera_id: int = Field(..., description="Source camera ID")
    to_camera_id: int = Field(..., description="Target camera ID")
    min_transit_seconds: float = Field(0.0, ge=0.0, description="Minimum transit duration")
    max_transit_seconds: float = Field(300.0, gt=0.0, description="Maximum transit window")

    @model_validator(mode="after")
    def validate_transit_bounds(self) -> TopologyEdgeRequest:
        if not (
            math.isfinite(self.min_transit_seconds)
            and math.isfinite(self.max_transit_seconds)
        ):
            raise ValueError("Transit durations must be finite")
        if self.max_transit_seconds < self.min_transit_seconds:
            raise ValueError("max_transit_seconds must be >= min_transit_seconds")
        return self


class FeatureMatchRequest(BaseModel):
    feature_vector: list[float] = Field(
        ..., min_length=1, max_length=1024, description="Visual feature vector (<=1024-dim)"
    )
    label: str | None = Field(None, max_length=64, description="Optional class filter (e.g. person, vehicle)")
    top_k: int = Field(5, ge=1, le=50, description="Number of matches to return")

    @field_validator("feature_vector")
    @classmethod
    def check_finite(cls, value: list[float]) -> list[float]:
        return _validate_finite_vector(value)


class IngestDetectionRequest(BaseModel):
    camera_id: int = Field(..., description="Camera ID reporting the detection")
    label: str = Field("person", max_length=64, description="Object class label")
    feature_vector: list[float] = Field(
        ..., min_length=1, max_length=1024, description="Visual feature vector (<=1024-dim)"
    )
    metadata: dict[str, Any] | None = Field(None, description="Optional detection metadata (bbox, confidence)")

    @field_validator("feature_vector")
    @classmethod
    def check_finite(cls, value: list[float]) -> list[float]:
        return _validate_finite_vector(value)

    @field_validator("metadata")
    @classmethod
    def check_metadata(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            validate_json_data(value)
        return value


@router.get("/tracks", summary="List active global tracks")
async def list_global_tracks(
    label: str | None = Query(None, max_length=64, description="Filter by class label"),
    camera_id: int | None = Query(None, description="Filter by camera ID"),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve active multi-camera global tracks for the current tenant."""
    tracks = global_cross_camera_tracker.get_active_tracks(current_user.tenant_id)
    filtered = []
    for t in tracks:
        if label and t.label != label:
            continue
        if camera_id and t.last_seen_camera_id != camera_id:
            continue
        filtered.append(
            {
                "global_id": t.global_id,
                "label": t.label,
                "first_seen_camera_id": t.first_seen_camera_id,
                "first_seen_at": t.first_seen_at.isoformat(),
                "last_seen_camera_id": t.last_seen_camera_id,
                "last_seen_at": t.last_seen_at.isoformat(),
                "total_sightings": t.total_sightings,
                "trajectory_points": len(t.trajectory),
                "status": t.status,
            }
        )
    return {"total": len(filtered), "tracks": filtered[:limit]}


@router.get("/tracks/{global_id}", summary="Get global track trajectory detail")
async def get_global_track_trajectory(
    global_id: str,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve complete spatial-temporal facility trajectory for a global track."""
    track = global_cross_camera_tracker.get_track_by_id(
        current_user.tenant_id, global_id
    )
    if track is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Global track '{global_id}' not found",
        )
    return {
        "global_id": track.global_id,
        "label": track.label,
        "first_seen_camera_id": track.first_seen_camera_id,
        "first_seen_at": track.first_seen_at.isoformat(),
        "last_seen_camera_id": track.last_seen_camera_id,
        "last_seen_at": track.last_seen_at.isoformat(),
        "total_sightings": track.total_sightings,
        "trajectory": track.trajectory,
        "status": track.status,
    }


@router.post("/match", summary="Match visual feature against global tracks")
async def match_feature(
    payload: FeatureMatchRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Query active global tracks using a visual Re-ID embedding."""
    try:
        import numpy as np
        vector = np.array(payload.feature_vector, dtype=np.float32)
    except ImportError:
        vector = [float(x) for x in payload.feature_vector]
    matches = global_cross_camera_tracker.match_feature(
        tenant_id=current_user.tenant_id,
        query_vector=vector,
        label=payload.label,
        top_k=payload.top_k,
    )
    return {"query_label": payload.label, "matches": matches}


@router.post("/ingest", summary="Ingest local camera detection into global tracker")
async def ingest_detection(
    payload: IngestDetectionRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Process a single camera detection into the multi-camera tracking engine."""
    require_write_access(current_user)
    await _require_tenant_camera(session, current_user.tenant_id, payload.camera_id)

    metadata = payload.metadata or {}
    if is_pattern_alert_type(str(metadata.get("alert_type") or "")) or any(
        key in metadata for key in ("pattern", "pattern_event_id")
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=EXCLUDED_DETAIL)
    alert_id = metadata.get("alert_id")
    if alert_id is not None:
        if not isinstance(alert_id, int) or isinstance(alert_id, bool):
            raise HTTPException(
                status_code=422,
                detail="alert_id must be an integer",
            )
        alert_res = await session.execute(
            select(Alert).where(
                Alert.id == alert_id, Alert.tenant_id == current_user.tenant_id
            )
        )
        if alert_res.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found"
            )
        await ensure_not_pattern_alert(session, current_user.tenant_id, alert_id)
    try:
        import numpy as np
        vector = np.array(payload.feature_vector, dtype=np.float32)
    except ImportError:
        vector = [float(x) for x in payload.feature_vector]
    track, is_new, score = global_cross_camera_tracker.process_detection(
        tenant_id=current_user.tenant_id,
        camera_id=payload.camera_id,
        label=payload.label,
        image_crop=None,
        feature_vector=vector,
        metadata=payload.metadata,
    )
    await log_audit(
        session,
        current_user.tenant_id,
        current_user.id,
        action="reid.ingest",
        resource_type="camera",
        resource_id=str(payload.camera_id),
        details={"global_id": track.global_id, "is_new_track": is_new},
    )
    await session.commit()
    return {
        "global_id": track.global_id,
        "is_new_track": is_new,
        "match_score": float(score),
        "total_sightings": track.total_sightings,
        "last_seen_camera_id": track.last_seen_camera_id,
    }


@router.post("/topology", summary="Configure camera handover topology edge")
async def set_topology(
    payload: TopologyEdgeRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Define adjacency and transit duration bounds between two cameras."""
    require_write_access(current_user)
    await _require_tenant_camera(session, current_user.tenant_id, payload.from_camera_id)

    to_cam = await session.get(Camera, payload.to_camera_id)
    if to_cam is not None:
        if to_cam.tenant_id != current_user.tenant_id or to_cam.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
            )
    elif load_config().environment == "production":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )

    tenant_edges = _tenant_topology.setdefault(current_user.tenant_id, {})
    tenant_edges[(payload.from_camera_id, payload.to_camera_id)] = (
        payload.min_transit_seconds,
        payload.max_transit_seconds,
    )
    global_cross_camera_tracker.handover_manager.set_topology_edge(
        from_camera_id=payload.from_camera_id,
        to_camera_id=payload.to_camera_id,
        min_transit_seconds=payload.min_transit_seconds,
        max_transit_seconds=payload.max_transit_seconds,
        tenant_id=current_user.tenant_id,
    )
    await log_audit(
        session,
        current_user.tenant_id,
        current_user.id,
        action="reid.set_topology",
        resource_type="reid_topology",
        resource_id=f"{payload.from_camera_id}->{payload.to_camera_id}",
        details=payload.model_dump(),
    )
    await session.commit()
    return {
        "status": "configured",
        "from_camera_id": payload.from_camera_id,
        "to_camera_id": payload.to_camera_id,
        "min_transit_seconds": payload.min_transit_seconds,
        "max_transit_seconds": payload.max_transit_seconds,
    }


@router.get("/topology", summary="List configured camera topology edges")
async def list_topology(
    limit: int = Query(200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List configured camera handover adjacency edges for this tenant."""
    tenant_edges = _tenant_topology.get(current_user.tenant_id, {})
    edges = [
        {
            "from_camera_id": from_cam,
            "to_camera_id": to_cam,
            "min_transit_seconds": min_sec,
            "max_transit_seconds": max_sec,
        }
        for (from_cam, to_cam), (min_sec, max_sec) in tenant_edges.items()
    ]
    return {"total": len(edges), "edges": edges[:limit]}


@router.get("/stats", summary="Re-ID cross-camera statistics")
async def get_reid_stats(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Summary metrics of active multi-camera tracks and handovers."""
    tracks = global_cross_camera_tracker.get_active_tracks(current_user.tenant_id)
    handovers = sum(
        sum(1 for pt in t.trajectory if pt.get("is_handover")) for t in tracks
    )
    return {
        "active_global_tracks": len(tracks),
        "total_cross_camera_handovers": handovers,
        "tracked_classes": list({t.label for t in tracks}),
    }


class PredictHandoverRequest(BaseModel):
    camera_id: int
    centroid_xy: tuple[float, float]
    velocity_xy: tuple[float, float]

    @field_validator("centroid_xy", "velocity_xy")
    @classmethod
    def check_finite_pair(cls, value: tuple[float, float]) -> tuple[float, float]:
        x, y = float(value[0]), float(value[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Coordinates and velocity must be finite")
        return (x, y)


@router.post("/predict-handover", summary="Predict cross-camera exit handover (F4.08)")
async def predict_handover(
    payload: PredictHandoverRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Rank downstream cameras for an exiting track (strictly tenant camera scoped)."""
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)
    tenant_edges = _tenant_topology.get(current_user.tenant_id, {})
    allowed_targets = {
        to_cam for (from_cam, to_cam) in tenant_edges if from_cam == payload.camera_id
    }
    preds = global_cross_camera_tracker.predictor.predict_handover(
        camera_id=payload.camera_id,
        centroid_xy=payload.centroid_xy,
        velocity_xy=payload.velocity_xy,
        allowed_targets=allowed_targets,
        tenant_id=current_user.tenant_id,
    )
    return {
        "camera_id": payload.camera_id,
        "predictions": [
            {
                "target_camera_id": p.target_camera_id,
                "probability": p.probability,
                "eta_min_s": p.eta_min_s,
                "eta_max_s": p.eta_max_s,
                "prewarm_window_s": p.prewarm_window_s,
                "exit_edge": p.exit_edge,
            }
            for p in preds
        ],
    }
