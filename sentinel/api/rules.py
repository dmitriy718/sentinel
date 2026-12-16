"""Multi-Condition Visual Zone Logic & Rule Canvas API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.inference.rule_engine import (
    SceneFrameState,
    SceneTrack,
    global_rule_evaluator,
)
from sentinel.models.camera import Camera
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.user import User
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/rules", tags=["rules"])

_MAX_AST_DEPTH = 8
_MAX_AST_NODES = 64


def _validate_graph_ast(graph_ast: dict[str, Any]) -> None:
    """Enforce bounded AST recursion depth (<= 8) and node count (<= 64)."""
    if not isinstance(graph_ast, dict) or not graph_ast:
        raise HTTPException(
            status_code=422,
            detail="graph_ast must be a non-empty object",
        )
    nodes_seen = 0

    def _walk(node: Any, depth: int) -> None:
        nonlocal nodes_seen
        if depth > _MAX_AST_DEPTH:
            raise HTTPException(
                status_code=422,
                detail=f"graph_ast exceeds maximum nesting depth of {_MAX_AST_DEPTH}",
            )
        if isinstance(node, dict):
            nodes_seen += 1
            if nodes_seen > _MAX_AST_NODES:
                raise HTTPException(
                    status_code=422,
                    detail=f"graph_ast exceeds maximum node count of {_MAX_AST_NODES}",
                )
            for value in node.values():
                if isinstance(value, dict):
                    _walk(value, depth + 1)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, (dict, list)):
                            _walk(item, depth + 1)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item, depth + 1)

    _walk(graph_ast, 1)


async def _require_tenant_camera(
    db: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    res = await db.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    cam = res.scalar_one_or_none()
    if cam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Camera not found",
        )
    return cam


class CreateRuleGraphRequest(BaseModel):
    camera_id: int = Field(..., ge=1, description="Camera ID binding this visual rule")
    name: str = Field(..., min_length=1, max_length=100, description="Human-readable rule name")
    description: str | None = Field(None, max_length=255, description="Rule description")
    graph_ast: dict[str, Any] = Field(..., description="Node-based Boolean rule graph AST")
    is_enabled: bool = Field(True, description="Enable rule evaluation")
    cooldown_seconds: int = Field(30, ge=0, le=86400, description="Cooldown interval between alerts")
    severity: str = Field(
        "warning", pattern=r"^(info|warning|critical)$", description="Severity level: info, warning, critical"
    )
    actions: list[str] | None = Field(None, max_length=16, description="Actions to execute upon trigger")


class UpdateRuleGraphRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=255)
    graph_ast: dict[str, Any] | None = None
    is_enabled: bool | None = None
    cooldown_seconds: int | None = Field(None, ge=0, le=86400)
    severity: str | None = Field(None, pattern=r"^(info|warning|critical)$")
    actions: list[str] | None = Field(None, max_length=16)


class EvaluateRuleRequest(BaseModel):
    graph_ast: dict[str, Any] = Field(..., description="Rule graph AST to evaluate")
    camera_id: int = Field(1, ge=1, description="Camera ID")
    tracks: list[dict[str, Any]] = Field(..., max_length=256, description="List of track objects in scene")


@router.get("/graphs", summary="List visual rule graphs")
async def list_rule_graphs(
    camera_id: int | None = Query(None, description="Filter by camera ID"),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve configured visual rule graphs for the tenant."""
    if camera_id is not None:
        await _require_tenant_camera(db, current_user.tenant_id, camera_id)
    query = (
        select(VisualRuleGraph)
        .join(Camera, Camera.id == VisualRuleGraph.camera_id)
        .where(
            VisualRuleGraph.tenant_id == current_user.tenant_id,
            Camera.tenant_id == current_user.tenant_id,
            Camera.deleted_at.is_(None),
        )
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
    require_write_access(current_user)
    _validate_graph_ast(payload.graph_ast)
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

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
    await db.flush()
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="rule_graph.create",
        resource_type="rule_graph",
        resource_id=str(graph.id),
        details={"camera_id": payload.camera_id, "name": payload.name},
    )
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
        select(VisualRuleGraph)
        .join(Camera, Camera.id == VisualRuleGraph.camera_id)
        .where(
            VisualRuleGraph.id == graph_id,
            VisualRuleGraph.tenant_id == current_user.tenant_id,
            Camera.tenant_id == current_user.tenant_id,
            Camera.deleted_at.is_(None),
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
    require_write_access(current_user)
    if payload.graph_ast is not None:
        _validate_graph_ast(payload.graph_ast)

    res = await db.execute(
        select(VisualRuleGraph)
        .join(Camera, Camera.id == VisualRuleGraph.camera_id)
        .where(
            VisualRuleGraph.id == graph_id,
            VisualRuleGraph.tenant_id == current_user.tenant_id,
            Camera.tenant_id == current_user.tenant_id,
            Camera.deleted_at.is_(None),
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

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="rule_graph.update",
        resource_type="rule_graph",
        resource_id=str(graph.id),
        details={"camera_id": graph.camera_id, "name": graph.name},
    )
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
    require_write_access(current_user)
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
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="rule_graph.delete",
        resource_type="rule_graph",
        resource_id=str(graph.id),
        details={"camera_id": graph.camera_id, "name": graph.name},
    )
    await db.delete(graph)
    await db.commit()
    return {"deleted": True, "id": graph_id}


@router.post("/evaluate", summary="Dry-run evaluate rule graph AST")
async def evaluate_rule_dry_run(
    payload: EvaluateRuleRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Dry-run test evaluation of a rule AST against scene telemetry."""
    require_write_access(current_user)
    _validate_graph_ast(payload.graph_ast)
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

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
