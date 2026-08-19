"""Multi-Camera Re-Identification (Re-ID) API router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from sentinel.api.deps import get_current_user
from sentinel.models.user import User
from sentinel.services.reid import (
    global_cross_camera_tracker,
)

router = APIRouter(prefix="/api/reid", tags=["reid"])


class TopologyEdgeRequest(BaseModel):
    from_camera_id: int = Field(..., description="Source camera ID")
    to_camera_id: int = Field(..., description="Target camera ID")
    min_transit_seconds: float = Field(0.0, ge=0.0, description="Minimum transit duration")
    max_transit_seconds: float = Field(300.0, gt=0.0, description="Maximum transit window")


class FeatureMatchRequest(BaseModel):
    feature_vector: list[float] = Field(..., description="512-dim visual feature vector")
    label: str | None = Field(None, description="Optional class filter (e.g. person, vehicle)")
    top_k: int = Field(5, ge=1, le=50, description="Number of matches to return")


class IngestDetectionRequest(BaseModel):
    camera_id: int = Field(..., description="Camera ID reporting the detection")
    label: str = Field("person", description="Object class label")
    feature_vector: list[float] = Field(..., description="512-dim visual feature vector")
    metadata: dict[str, Any] | None = Field(None, description="Optional detection metadata (bbox, confidence)")


@router.get("/tracks", summary="List active global tracks")
async def list_global_tracks(
    label: str | None = Query(None, description="Filter by class label"),
    camera_id: int | None = Query(None, description="Filter by camera ID"),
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
    return {"total": len(filtered), "tracks": filtered}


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
    """Query active global tracks using a 512-dim visual Re-ID embedding."""
    try:
        import numpy as np
        vector = np.array(payload.feature_vector, dtype=np.float32)
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="NumPy is required for Re-ID feature matching",
        )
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
) -> dict[str, Any]:
    """Process a single camera detection into the multi-camera tracking engine."""
    try:
        import numpy as np
        vector = np.array(payload.feature_vector, dtype=np.float32)
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="NumPy is required for Re-ID detection ingestion",
        )
    track, is_new, score = global_cross_camera_tracker.process_detection(
        tenant_id=current_user.tenant_id,
        camera_id=payload.camera_id,
        label=payload.label,
        image_crop=None,
        feature_vector=vector,
        metadata=payload.metadata,
    )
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
) -> dict[str, Any]:
    """Define adjacency and transit duration bounds between two cameras."""
    global_cross_camera_tracker.handover_manager.set_topology_edge(
        from_camera_id=payload.from_camera_id,
        to_camera_id=payload.to_camera_id,
        min_transit_seconds=payload.min_transit_seconds,
        max_transit_seconds=payload.max_transit_seconds,
    )
    return {
        "status": "configured",
        "from_camera_id": payload.from_camera_id,
        "to_camera_id": payload.to_camera_id,
        "min_transit_seconds": payload.min_transit_seconds,
        "max_transit_seconds": payload.max_transit_seconds,
    }


@router.get("/topology", summary="List configured camera topology edges")
async def list_topology(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List all configured camera handover adjacency edges."""
    edges = []
    for (
        from_cam,
        to_cam,
    ), (
        min_sec,
        max_sec,
    ) in global_cross_camera_tracker.handover_manager._topology.items():
        edges.append(
            {
                "from_camera_id": from_cam,
                "to_camera_id": to_cam,
                "min_transit_seconds": min_sec,
                "max_transit_seconds": max_sec,
            }
        )
    return {"total": len(edges), "edges": edges}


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
