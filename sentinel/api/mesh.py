"""Decentralized Sentinel Mesh API Router."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_authenticated_user,
    get_current_user,
    get_db_session,
    require_owner,
    require_platform_admin,
)
from sentinel.mesh.orchestrator import (
    get_tenant_mesh_orchestrator,
    global_mesh_orchestrator,
)
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.user import User
from sentinel.utils.security import get_device_key

router = APIRouter(prefix="/api/mesh", tags=["mesh"])

MESH_SIG_HEADER = "X-Sentinel-Mesh-Signature"
MESH_TS_HEADER = "X-Sentinel-Mesh-Timestamp"
MESH_TIMESTAMP_SKEW_SECONDS = 60
_bearer = HTTPBearer(auto_error=False)


def _mesh_shared_secret() -> bytes:
    configured = os.environ.get("SENTINEL_MESH_SHARED_SECRET")
    if configured:
        return configured.encode("utf-8")
    return get_device_key()


def compute_mesh_signature(
    timestamp: str,
    body_bytes: bytes,
    *,
    secret: bytes | None = None,
) -> str:
    """Compute cluster HMAC-SHA256 signature ``HMAC(secret, f"{timestamp}." + body_bytes)``."""
    key = secret if secret is not None else _mesh_shared_secret()
    return hmac.new(
        key,
        timestamp.encode("utf-8") + b"." + body_bytes,
        hashlib.sha256,
    ).hexdigest()


class RegisterMeshNodeRequest(BaseModel):
    node_id: str = Field(..., max_length=64, description="Unique node identifier, e.g. orin-node-02")
    hostname: str = Field(..., max_length=100)
    ip_address: str = Field(..., max_length=45)
    port: int = Field(8000, ge=1, le=65535)
    capacity: int = Field(8, ge=1, le=64, description="Maximum concurrent video streams")
    role: str = Field("follower", description="Initial role: leader or follower")


class MeshHeartbeatRequest(BaseModel):
    node_id: str = Field(..., max_length=64)
    hostname: str = Field(..., max_length=100)
    ip_address: str = Field(..., max_length=45)
    port: int = Field(8000, ge=1, le=65535)
    capacity: int = Field(8, ge=1, le=64)
    role: str = Field("follower", max_length=32)
    term: int = Field(1, ge=1)


class TriggerFailoverRequest(BaseModel):
    failed_node_id: str = Field(..., max_length=64, description="ID of offline/failed node")


async def _verify_mesh_heartbeat_auth(
    request: Request,
    payload: MeshHeartbeatRequest,
    credentials: HTTPAuthorizationCredentials | None,
    db: AsyncSession,
) -> None:
    sig_header = request.headers.get(MESH_SIG_HEADER)
    ts_header = request.headers.get(MESH_TS_HEADER)

    if sig_header is not None or ts_header is not None:
        if not sig_header or not ts_header:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing mesh signature or timestamp header",
            )
        try:
            ts_val = float(ts_header.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid mesh timestamp header",
            ) from exc

        if abs(time.time() - ts_val) > MESH_TIMESTAMP_SKEW_SECONDS:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Mesh heartbeat timestamp outside allowed window",
            )

        raw_body = await request.body()
        canonical_body = json.dumps(
            payload.model_dump(), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        provided = sig_header.strip().lower()
        if provided.startswith("sha256="):
            provided = provided[7:]

        expected_raw = compute_mesh_signature(ts_header.strip(), raw_body)
        expected_canon = compute_mesh_signature(ts_header.strip(), canonical_body)
        if not (
            hmac.compare_digest(provided, expected_raw)
            or hmac.compare_digest(provided, expected_canon)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid mesh heartbeat signature",
            )
        return

    user = await get_authenticated_user(request, credentials=credentials, session=db)
    if user.password_change_required:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Password change required",
        )
    if not user.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Platform administrator or cluster HMAC signature required",
        )
    require_platform_admin(user)


@router.get("/nodes", summary="List cluster peer nodes")
async def list_mesh_nodes(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve all cluster nodes and live health status (read-only, tenant-scoped)."""
    res = await db.execute(
        select(MeshNode).where(MeshNode.tenant_id == current_user.tenant_id)
    )
    nodes = res.scalars().all()

    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    return {
        "leader_id": orch.leader_id,
        "current_term": orch.current_term,
        "local_node_id": orch.node_id,
        "total_nodes": len(nodes),
        "nodes": [
            {
                "id": n.id,
                "node_id": n.node_id,
                "hostname": n.hostname,
                "ip_address": n.ip_address,
                "port": n.port,
                "role": n.role,
                "capacity": n.capacity_streams,
                "is_active": n.is_active,
                "last_heartbeat": n.last_heartbeat_at.isoformat(),
            }
            for n in nodes
        ],
    }


@router.post("/nodes/register", summary="Register or join cluster node", status_code=status.HTTP_201_CREATED)
async def register_mesh_node(
    payload: RegisterMeshNodeRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register a new edge appliance node into the local mesh cluster."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)

    orch.record_heartbeat(
        node_id=payload.node_id,
        hostname=payload.hostname,
        ip_address=payload.ip_address,
        port=payload.port,
        capacity=payload.capacity,
        role=payload.role,
        term=orch.current_term,
    )
    await orch.sync_nodes_to_db(db, current_user.tenant_id)

    return {
        "node_id": payload.node_id,
        "status": "registered",
        "leader_id": orch.leader_id,
        "term": orch.current_term,
    }


@router.post("/heartbeat", summary="Ingest peer node heartbeat")
async def node_heartbeat(
    payload: MeshHeartbeatRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Ingest periodic heartbeat from an authenticated peer cluster node."""
    await _verify_mesh_heartbeat_auth(request, payload, credentials, db)
    node_row = await db.scalar(select(MeshNode).where(MeshNode.node_id == payload.node_id).limit(1))
    orch = (
        get_tenant_mesh_orchestrator(node_row.tenant_id)
        if node_row is not None
        else global_mesh_orchestrator
    )
    orch.record_heartbeat(
        node_id=payload.node_id,
        hostname=payload.hostname,
        ip_address=payload.ip_address,
        port=payload.port,
        capacity=payload.capacity,
        role=payload.role,
        term=payload.term,
    )
    return {
        "status": "acknowledged",
        "leader_id": orch.leader_id,
        "term": orch.current_term,
    }


@router.get("/leases", summary="List distributed camera stream leases")
async def list_stream_leases(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List all camera stream leases distributed across the cluster."""
    res = await db.execute(
        select(MeshStreamLease).where(MeshStreamLease.tenant_id == current_user.tenant_id)
    )
    leases = res.scalars().all()

    return {
        "total_leases": len(leases),
        "leases": [
            {
                "id": lease.id,
                "camera_id": lease.camera_id,
                "assigned_node_id": lease.assigned_node_id,
                "primary_node_id": lease.primary_node_id,
                "is_failover_active": lease.is_failover_active,
                "updated_at": lease.lease_updated_at.isoformat(),
            }
            for lease in leases
        ],
    }


@router.post("/leases/rebalance", summary="Rebalance camera stream leases across cluster")
async def rebalance_leases(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Evenly distribute camera streams across all active cluster nodes."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    leases = await orch.rebalance_leases(db, current_user.tenant_id)

    return {
        "rebalanced_count": len(leases),
        "message": f"Successfully distributed {len(leases)} camera streams across cluster",
    }


@router.post("/failover", summary="Trigger node failover evacuation")
async def trigger_failover(
    payload: TriggerFailoverRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Evacuate all camera streams from an offline node to healthy peer nodes."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    tenant_node = await db.scalar(
        select(MeshNode).where(
            MeshNode.tenant_id == current_user.tenant_id,
            MeshNode.node_id == payload.failed_node_id,
        )
    )
    if tenant_node is None and payload.failed_node_id not in getattr(orch, "_nodes", {}):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mesh node not found in tenant",
        )
    reassigned = await orch.failover_node(
        db=db,
        tenant_id=current_user.tenant_id,
        failed_node_id=payload.failed_node_id,
    )
    return {
        "failed_node_id": payload.failed_node_id,
        "evacuated_streams": len(reassigned),
        "reassigned_leases": [
            {"camera_id": lease.camera_id, "new_node_id": lease.assigned_node_id}
            for lease in reassigned
        ],
    }


@router.post("/election", summary="Trigger Raft leader election")
async def trigger_election(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Trigger leader election across edge nodes."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    won, msg = orch.start_election()
    return {
        "election_successful": won,
        "leader_id": orch.leader_id,
        "term": orch.current_term,
        "message": msg,
    }
