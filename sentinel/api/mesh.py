"""Decentralized Sentinel Mesh API Router (Quorum-Fenced Leader Lease & Two-Phase Stream Handoff)."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import redis as redis_lib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_authenticated_user,
    get_current_user,
    get_db_session,
    require_owner,
    require_platform_admin,
)
from sentinel.config import load_config
from sentinel.mesh.orchestrator import (
    HANDOFF_STATUS_ACTIVE,
    HANDOFF_STATUS_FAILED,
    HANDOFF_STATUS_PENDING,
    MESH_SIG_HEADER,
    MESH_TS_HEADER,
    StaleFencingTokenError,
    compute_mesh_hmac_signature,
    get_tenant_mesh_orchestrator,
)
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.user import User
from sentinel.utils.security import get_device_key

logger = logging.getLogger("sentinel.api.mesh")

router = APIRouter(prefix="/api/mesh", tags=["mesh"])

MESH_TIMESTAMP_SKEW_SECONDS = 60
MESH_REPLAY_TTL_SECONDS = 120
MESH_TENANT_HEADER = "X-Sentinel-Mesh-Tenant"
_MAX_MESH_REPLAY = 10_000
_MESH_REDIS_COOLDOWN_SEC = 2.0
_last_mesh_redis_failure = 0.0
_mesh_replay_lock = threading.Lock()
_mesh_replay_seen: OrderedDict[str, float] = OrderedDict()
_bearer = HTTPBearer(auto_error=False)


def _mesh_shared_secret() -> bytes:
    configured = (os.environ.get("SENTINEL_MESH_SHARED_SECRET") or "").strip()
    if configured:
        return configured.encode("utf-8")
    if load_config().environment == "production":
        raise RuntimeError("SENTINEL_MESH_SHARED_SECRET is not configured")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"sentinel-mesh-hmac-v1",
        info=b"mesh-peer-auth-fallback",
    ).derive(get_device_key())


def _consume_mesh_replay(ts_header: str, sig_hex: str) -> None:
    """Reject replayed ``(timestamp, signature)`` pairs across the cluster."""
    global _last_mesh_redis_failure
    cfg = load_config()
    is_prod = cfg.environment == "production"
    nonce_digest = hashlib.sha256(f"{ts_header}:{sig_hex}".encode("utf-8")).hexdigest()
    redis_key = f"sentinel:mesh:replay:{nonce_digest}"

    now_mono = time.monotonic()
    if is_prod or (now_mono - _last_mesh_redis_failure >= _MESH_REDIS_COOLDOWN_SEC):
        client = None
        try:
            client = redis_lib.Redis.from_url(
                cfg.redis.url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            stored = client.set(redis_key, "1", nx=True, ex=MESH_REPLAY_TTL_SECONDS)
            if not stored:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Mesh request replay detected",
                )
            return
        except HTTPException:
            raise
        except (redis_lib.RedisError, OSError) as exc:
            _last_mesh_redis_failure = time.monotonic()
            if is_prod:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Mesh replay protection broker is unavailable",
                ) from exc
            logger.warning("Redis unavailable for mesh replay protection; using local fallback")
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    expiry = now_mono + float(MESH_REPLAY_TTL_SECONDS)
    with _mesh_replay_lock:
        while _mesh_replay_seen:
            oldest_key, oldest_exp = next(iter(_mesh_replay_seen.items()))
            if oldest_exp <= now_mono:
                _mesh_replay_seen.popitem(last=False)
            else:
                break
        if nonce_digest in _mesh_replay_seen:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Mesh request replay detected",
            )
        if len(_mesh_replay_seen) >= _MAX_MESH_REPLAY:
            _mesh_replay_seen.popitem(last=False)
        _mesh_replay_seen[nonce_digest] = expiry
        _mesh_replay_seen.move_to_end(nonce_digest)


def compute_mesh_signature(
    timestamp: str,
    body_bytes: bytes,
    *,
    secret: bytes | None = None,
) -> str:
    """Compute cluster HMAC-SHA256 signature ``HMAC(secret, f"{timestamp}." + body_bytes)``."""
    key = secret if secret is not None else _mesh_shared_secret()
    return compute_mesh_hmac_signature(timestamp, body_bytes, secret=key)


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
    term: int = Field(0, ge=0)
    fencing_token: int | None = Field(None, ge=0)


class MeshVoteRequest(BaseModel):
    candidate_id: str = Field(..., max_length=128)
    term: int = Field(..., ge=1)
    fencing_token: int = Field(0, ge=0)


class MeshHandoffAckRequest(BaseModel):
    target_node_id: str = Field(..., max_length=128)
    camera_id: int = Field(..., ge=1)
    fencing_token: int = Field(..., ge=0)


class TriggerFailoverRequest(BaseModel):
    failed_node_id: str = Field(..., max_length=64, description="ID of offline/failed node")


async def _verify_mesh_peer_auth(
    request: Request,
    payload: BaseModel,
    credentials: HTTPAuthorizationCredentials | None,
    db: AsyncSession,
) -> int | None:
    sig_header = request.headers.get(MESH_SIG_HEADER)
    ts_header = request.headers.get(MESH_TS_HEADER)
    tenant_header_raw = request.headers.get(MESH_TENANT_HEADER)
    tenant_id_filter: int | None = None
    if tenant_header_raw is not None:
        try:
            tenant_id_filter = int(tenant_header_raw.strip())
            if tenant_id_filter < 1:
                raise ValueError("tenant_id must be >= 1")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid mesh tenant header",
            ) from exc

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

        try:
            expected_raw = compute_mesh_signature(ts_header.strip(), raw_body)
            expected_canon = compute_mesh_signature(ts_header.strip(), canonical_body)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc
        if not (
            hmac.compare_digest(provided, expected_raw)
            or hmac.compare_digest(provided, expected_canon)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid mesh heartbeat signature",
            )
        _consume_mesh_replay(ts_header.strip(), provided)
        return tenant_id_filter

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
    return tenant_id_filter


async def _resolve_tenant_orchestrator(
    db: AsyncSession,
    node_id: str,
    tenant_id_filter: int | None,
):
    stmt = select(MeshNode).where(MeshNode.node_id == node_id)
    if tenant_id_filter is not None:
        stmt = stmt.where(MeshNode.tenant_id == tenant_id_filter)
    rows = (await db.execute(stmt.limit(2))).scalars().all()
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mesh node is not registered",
        )
    if len(rows) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ambiguous mesh node_id across tenants; specify X-Sentinel-Mesh-Tenant",
        )
    node_row = rows[0]
    return node_row, get_tenant_mesh_orchestrator(node_row.tenant_id)


@router.get("/status", summary="Get mesh cluster quorum, fencing, and handoff status")
async def get_mesh_status(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return quorum-fenced leader lease and two-phase stream handoff health for this tenant."""
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    node_res = await db.execute(
        select(MeshNode).where(MeshNode.tenant_id == current_user.tenant_id)
    )
    nodes = node_res.scalars().all()
    lease_res = await db.execute(
        select(MeshStreamLease).where(MeshStreamLease.tenant_id == current_user.tenant_id)
    )
    leases = lease_res.scalars().all()

    return {
        "protocol": orch.protocol,
        "local_node_id": orch.node_id,
        "role": orch.role.value,
        "leader_id": orch.leader_id,
        "current_term": orch.current_term,
        "voted_for": orch.voted_for,
        "fencing_token": orch.fencing_token,
        "quorum_size": orch.quorum_size,
        "total_cluster_nodes": orch.total_cluster_nodes,
        "healthy_peers": len(orch.get_healthy_nodes()),
        "registered_nodes": len(nodes),
        "active_leases": sum(1 for lease in leases if lease.handoff_status == HANDOFF_STATUS_ACTIVE),
        "pending_handoff_cameras": [
            lease.camera_id
            for lease in leases
            if lease.handoff_status == HANDOFF_STATUS_PENDING
        ],
        "failed_handoff_cameras": [
            lease.camera_id
            for lease in leases
            if lease.handoff_status == HANDOFF_STATUS_FAILED
        ],
    }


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
        "protocol": orch.protocol,
        "role": orch.role.value,
        "leader_id": orch.leader_id,
        "current_term": orch.current_term,
        "fencing_token": orch.fencing_token,
        "quorum_size": orch.quorum_size,
        "total_cluster_nodes": orch.total_cluster_nodes,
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
                "current_term": n.current_term,
                "voted_for": n.voted_for,
                "fencing_token": n.fencing_token,
                "capacity": n.capacity_streams,
                "is_active": n.is_active,
                "last_heartbeat": n.last_heartbeat_at.isoformat(),
            }
            for n in nodes
        ],
    }


@router.post(
    "/nodes/register",
    summary="Register or join cluster node",
    status_code=status.HTTP_201_CREATED,
)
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
        "protocol": orch.protocol,
        "node_id": payload.node_id,
        "status": "registered",
        "leader_id": orch.leader_id,
        "term": orch.current_term,
        "current_term": orch.current_term,
        "fencing_token": orch.fencing_token,
        "quorum_size": orch.quorum_size,
        "total_cluster_nodes": orch.total_cluster_nodes,
    }


@router.post("/heartbeat", summary="Ingest peer node heartbeat")
async def node_heartbeat(
    payload: MeshHeartbeatRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Ingest periodic heartbeat from an authenticated peer cluster node."""
    tenant_id_filter = await _verify_mesh_peer_auth(request, payload, credentials, db)
    _node_row, orch = await _resolve_tenant_orchestrator(db, payload.node_id, tenant_id_filter)
    try:
        orch.record_heartbeat(
            node_id=payload.node_id,
            hostname=payload.hostname,
            ip_address=payload.ip_address,
            port=payload.port,
            capacity=payload.capacity,
            role=payload.role,
            term=payload.term,
            fencing_token=payload.fencing_token,
        )
    except StaleFencingTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return {
        "protocol": orch.protocol,
        "status": "acknowledged",
        "leader_id": orch.leader_id,
        "term": orch.current_term,
        "current_term": orch.current_term,
        "fencing_token": orch.fencing_token,
    }


@router.post("/request-vote", summary="Handle peer RequestVote RPC")
async def peer_request_vote(
    payload: MeshVoteRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Handle an authenticated RequestVote RPC enforcing single-vote-per-term."""
    tenant_id_filter = await _verify_mesh_peer_auth(request, payload, credentials, db)
    node_row, orch = await _resolve_tenant_orchestrator(db, payload.candidate_id, tenant_id_filter)
    resp = orch.request_vote(
        candidate_id=payload.candidate_id,
        term=payload.term,
        fencing_token=payload.fencing_token,
    )
    await orch.sync_nodes_to_db(db, node_row.tenant_id)
    return {
        "protocol": orch.protocol,
        "voter_id": resp.voter_id,
        "term": resp.term,
        "vote_granted": resp.vote_granted,
        "fencing_token": resp.fencing_token,
        "reason": resp.reason,
    }


@router.post("/handoff-ack", summary="Handle peer two-phase stream handoff ACK RPC")
async def peer_handoff_ack(
    payload: MeshHandoffAckRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Handle an authenticated phase-2 stream handoff acknowledgement from a peer node."""
    tenant_id_filter = await _verify_mesh_peer_auth(request, payload, credentials, db)
    _node_row, orch = await _resolve_tenant_orchestrator(
        db, payload.target_node_id, tenant_id_filter
    )
    try:
        orch.validate_fencing_token(orch.fencing_token, payload.fencing_token)
    except StaleFencingTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    orch.fencing_token = max(orch.fencing_token, int(payload.fencing_token))
    return {
        "protocol": orch.protocol,
        "acknowledged": True,
        "node_id": orch.node_id,
        "camera_id": payload.camera_id,
        "fencing_token": orch.fencing_token,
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
                "fencing_token": lease.fencing_token,
                "handoff_status": lease.handoff_status,
                "handoff_target_node_id": lease.handoff_target_node_id,
                "handoff_acked_at": (
                    lease.handoff_acked_at.isoformat() if lease.handoff_acked_at else None
                ),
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
    try:
        leases = await orch.rebalance_leases(db, current_user.tenant_id)
    except StaleFencingTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return {
        "protocol": orch.protocol,
        "fencing_token": orch.fencing_token,
        "rebalanced_count": len(leases),
        "message": f"Successfully distributed {len(leases)} camera streams across cluster",
    }


@router.post("/failover", summary="Trigger two-phase node failover evacuation")
async def trigger_failover(
    payload: TriggerFailoverRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Evacuate camera streams from an offline node using two-phase handoff with target ACK."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    tenant_node = await db.scalar(
        select(MeshNode).where(
            MeshNode.tenant_id == current_user.tenant_id,
            MeshNode.node_id == payload.failed_node_id,
        )
    )
    if tenant_node is None and payload.failed_node_id not in orch.peers:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mesh node not found in tenant",
        )
    try:
        report = await orch.failover_node(
            db=db,
            tenant_id=current_user.tenant_id,
            failed_node_id=payload.failed_node_id,
        )
    except StaleFencingTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return {
        "protocol": orch.protocol,
        "status": report.status,
        "failed_node_id": payload.failed_node_id,
        "current_term": orch.current_term,
        "fencing_token": report.fencing_token,
        "quorum_size": orch.quorum_size,
        "total_cluster_nodes": orch.total_cluster_nodes,
        "evacuated_streams": len(report.evacuated_leases),
        "evacuated_cameras": report.evacuated_cameras,
        "failed_handoff_cameras": report.failed_handoff_cameras,
        "handoff_errors": report.handoff_errors,
        "reassigned_leases": [
            {
                "camera_id": lease.camera_id,
                "new_node_id": lease.assigned_node_id,
                "fencing_token": lease.fencing_token,
                "handoff_status": lease.handoff_status,
                "handoff_acked_at": (
                    lease.handoff_acked_at.isoformat() if lease.handoff_acked_at else None
                ),
            }
            for lease in report.evacuated_leases
        ],
    }


@router.post("/election", summary="Trigger quorum-fenced leader lease election")
async def trigger_election(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Trigger a quorum-fenced leader lease election across cluster nodes."""
    require_owner(current_user)
    orch = get_tenant_mesh_orchestrator(current_user.tenant_id)
    won, msg = orch.start_election()
    await orch.sync_nodes_to_db(db, current_user.tenant_id)
    return {
        "protocol": orch.protocol,
        "election_successful": won,
        "role": orch.role.value,
        "leader_id": orch.leader_id,
        "term": orch.current_term,
        "current_term": orch.current_term,
        "fencing_token": orch.fencing_token,
        "quorum_size": orch.quorum_size,
        "total_cluster_nodes": orch.total_cluster_nodes,
        "granted_votes": orch.last_election_votes,
        "message": msg,
    }
