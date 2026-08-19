"""Multi-Condition Visual Zone Logic & Rule Canvas API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.inference.rule_engine import (
    SceneFrameState,
    SceneTrack,
    global_rule_evaluator,
)
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.user import User

router = APIRouter(prefix="/api/rules", tags=["rules"])


class CreateRuleGraphRequest(BaseModel):
    camera_id: int = Field(..., description="Camera ID binding this visual rule")
    name: str = Field(..., max_length=100, description="Human-readable rule name")
    description: str | None = Field(None, max_length=255, description="Rule description")
    graph_ast: dict[str, Any] = Field(..., description="Node-based Boolean rule graph AST")
    is_enabled: bool = Field(True, description="Enable rule evaluation")
    cooldown_seconds: int = Field(30, ge=0, description="Cooldown interval between alerts")
    severity: str = Field("warning", description="Severity level: info, warning, critical")
    actions: list[str] | None = Field(None, description="Actions to execute upon trigger")


class UpdateRuleGraphRequest(BaseModel):
    name: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=255)
    graph_ast: dict[str, Any] | None = None
    is_enabled: bool | None = None
    cooldown_seconds: int | None = None
    severity: str | None = None
    actions: list[str] | None = None


class EvaluateRuleRequest(BaseModel):
    graph_ast: dict[str, Any] = Field(..., description="Rule graph AST to evaluate")
    camera_id: int = Field(1, description="Camera ID")
    tracks: list[dict[str, Any]] = Field(..., description="List of track objects in scene")


@router.get("/graphs", summary="List visual rule graphs")
async def list_rule_graphs(
    camera_id: int | None = Query(None, description="Filter by camera ID"),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve configured visual rule graphs for the tenant."""
    query = select(VisualRuleGraph).where(
        VisualRuleGraph.tenant_id == current_user.tenant_id
    )
    if camera_id is not None:
        query = query.where(VisualRuleGraph.camera_id == camera_id)

    res = await db.execute(query)
    graphs = res.scalars().all()

    return {
        "total": len(graphs),
        "graphs": [
            {
                "id": g.id,
                "camera_id": g.camera_id,
                "name": g.name,
                "description": g.description,
                "graph_ast": g.graph_ast,
                "is_enabled": g.is_enabled,
                "cooldown_seconds": g.cooldown_seconds,
                "severity": g.severity,
                "actions": g.actions or [],
                "created_at": g.created_at.isoformat(),
            }
            for g in graphs
        ],
    }


@router.post("/graphs", summary="Create visual rule graph", status_code=status.HTTP_201_CREATED)
async def create_rule_graph(
    payload: CreateRuleGraphRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Create a node-based Boolean rule graph for visual zone logic."""
    graph = VisualRuleGraph(
        tenant_id=current_user.tenant_id,
        camera_id=payload.camera_id,
        name=payload.name,
        description=payload.description,
        graph_ast=payload.graph_ast,
        is_enabled=payload.is_enabled,
        cooldown_seconds=payload.cooldown_seconds,
        severity=payload.severity,
        actions=payload.actions or ["create_alert"],
    )
    db.add(graph)
    await db.commit()
    await db.refresh(graph)

    return {
        "id": graph.id,
        "camera_id": graph.camera_id,
        "name": graph.name,
        "graph_ast": graph.graph_ast,
        "is_enabled": graph.is_enabled,
        "created_at": graph.created_at.isoformat(),
    }


@router.get("/graphs/{graph_id}", summary="Get visual rule graph detail")
async def get_rule_graph(
    graph_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve specific rule graph AST by ID."""
    res = await db.execute(
        select(VisualRuleGraph).where(
            VisualRuleGraph.id == graph_id,
            VisualRuleGraph.tenant_id == current_user.tenant_id,
        )
    )
    graph = res.scalar_one_or_none()
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule graph {graph_id} not found",
        )
    return {
        "id": graph.id,
        "camera_id": graph.camera_id,
        "name": graph.name,
        "description": graph.description,
        "graph_ast": graph.graph_ast,
        "is_enabled": graph.is_enabled,
        "cooldown_seconds": graph.cooldown_seconds,
        "severity": graph.severity,
        "actions": graph.actions or [],
    }


@router.put("/graphs/{graph_id}", summary="Update visual rule graph")
async def update_rule_graph(
    graph_id: int,
    payload: UpdateRuleGraphRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update rule graph configuration or AST."""
    res = await db.execute(
        select(VisualRuleGraph).where(
            VisualRuleGraph.id == graph_id,
            VisualRuleGraph.tenant_id == current_user.tenant_id,
        )
    )
    graph = res.scalar_one_or_none()
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule graph {graph_id} not found",
        )

    if payload.name is not None:
        graph.name = payload.name
    if payload.description is not None:
        graph.description = payload.description
    if payload.graph_ast is not None:
        graph.graph_ast = payload.graph_ast
    if payload.is_enabled is not None:
        graph.is_enabled = payload.is_enabled
    if payload.cooldown_seconds is not None:
        graph.cooldown_seconds = payload.cooldown_seconds
    if payload.severity is not None:
        graph.severity = payload.severity
    if payload.actions is not None:
        graph.actions = payload.actions

    await db.commit()
    await db.refresh(graph)
    return {"id": graph.id, "name": graph.name, "is_enabled": graph.is_enabled}


@router.delete("/graphs/{graph_id}", summary="Delete visual rule graph")
async def delete_rule_graph(
    graph_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Delete a rule graph."""
    res = await db.execute(
        select(VisualRuleGraph).where(
            VisualRuleGraph.id == graph_id,
            VisualRuleGraph.tenant_id == current_user.tenant_id,
        )
    )
    graph = res.scalar_one_or_none()
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule graph {graph_id} not found",
        )
    await db.delete(graph)
    await db.commit()
    return {"deleted": True, "id": graph_id}


@router.post("/evaluate", summary="Dry-run evaluate rule graph AST")
async def evaluate_rule_dry_run(
    payload: EvaluateRuleRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Dry-run test evaluation of a rule AST against scene telemetry."""
    scene_tracks = [
        SceneTrack(
            track_id=t.get("track_id", i + 1),
            class_name=t.get("class_name", "person"),
            bbox=t.get("bbox", [0, 0, 100, 100]),
            dwell_time_seconds=float(t.get("dwell_time_seconds", 0.0)),
            speed=float(t.get("speed", 0.0)),
            current_zones=t.get("current_zones", []),
            crossed_tripwires=t.get("crossed_tripwires", []),
        )
        for i, t in enumerate(payload.tracks)
    ]
    frame_state = SceneFrameState(
        camera_id=payload.camera_id,
        tracks=scene_tracks,
    )
    eval_result = global_rule_evaluator.evaluate(
        graph_ast=payload.graph_ast,
        frame_state=frame_state,
        rule_name="Dry Run",
    )
    return {
        "triggered": eval_result.triggered,
        "activated_conditions": eval_result.activated_conditions,
        "matching_track_ids": eval_result.matching_track_ids,
        "explanation": eval_result.explanation,
    }
