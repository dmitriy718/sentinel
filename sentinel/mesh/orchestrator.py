"""Decentralized Sentinel Mesh Orchestrator: Quorum-Fenced Leader Lease & Two-Phase Stream Handoff Protocol."""

from __future__ import annotations

import asyncio
import concurrent.futures
import enum
import hashlib
import hmac
import inspect
import ipaddress
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.camera import Camera
from sentinel.models.mesh import MeshNode, MeshStreamLease

logger = logging.getLogger("sentinel.mesh")

MESH_PROTOCOL_NAME = "quorum_fenced_lease"
HANDOFF_STATUS_ACTIVE = "active"
HANDOFF_STATUS_PENDING = "pending_handoff"
HANDOFF_STATUS_FAILED = "handoff_failed"
MESH_SIG_HEADER = "X-Sentinel-Mesh-Signature"
MESH_TS_HEADER = "X-Sentinel-Mesh-Timestamp"


def compute_mesh_hmac_signature(
    timestamp: str,
    body_bytes: bytes,
    *,
    secret: bytes | str,
) -> str:
    """Compute cluster HMAC-SHA256 signature ``HMAC(secret, f"{timestamp}." + body_bytes)``."""
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    return hmac.new(
        key,
        timestamp.encode("utf-8") + b"." + body_bytes,
        hashlib.sha256,
    ).hexdigest()


def parse_mesh_peers_env(raw: str | None = None) -> tuple[list[str], dict[str, str]]:
    """Parse ``SENTINEL_MESH_PEERS`` into ``(member_ids, peer_urls)``.

    Accepts comma-separated entries in any of these forms:
    - ``node-b=https://10.0.0.2:8000`` (explicit ``node_id=base_url``)
    - ``https://10.0.0.2:8000`` (base URL; ``netloc`` becomes the peer member ID)
    - ``node-b`` (bare peer member ID without HTTP transport URL)
    """
    value = os.environ.get("SENTINEL_MESH_PEERS", "") if raw is None else raw
    member_ids: list[str] = []
    seen: set[str] = set()
    peer_urls: dict[str, str] = {}

    for part in str(value).split(","):
        token = part.strip()
        if not token:
            continue
        peer_id = ""
        peer_url: str | None = None
        if "=" in token and "://" in token.split("=", 1)[1]:
            lhs, rhs = token.split("=", 1)
            cand_id = lhs.strip()
            cand_url = rhs.strip().rstrip("/")
            parsed = urlsplit(cand_url)
            if cand_id and parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
                peer_id = cand_id
                peer_url = cand_url
        elif token.lower().startswith(("http://", "https://")):
            cand_url = token.rstrip("/")
            parsed = urlsplit(cand_url)
            if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
                peer_id = parsed.netloc
                peer_url = cand_url
        else:
            peer_id = token

        if not peer_id:
            continue
        if peer_id not in seen:
            seen.add(peer_id)
            member_ids.append(peer_id)
        if peer_url is not None:
            peer_urls[peer_id] = peer_url

    return member_ids, peer_urls


def _is_internal_mesh_host(hostname: str) -> bool:
    """Return True for loopback or RFC1918 private LAN peers (excluding link-local metadata IPs)."""
    clean = hostname.strip().lower().strip("[]")
    if clean == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    return bool(ip.is_loopback or ip.is_private)


def _create_mesh_peer_async_client(
    base_url: str,
    *,
    timeout_sec: float,
    transport: Any | None = None,
) -> Any:
    """Build a hardened ``httpx.AsyncClient`` for authenticated mesh peer RPCs.

    Public peer endpoints use ``create_safe_public_async_client`` (SSRF + DNS-pinning);
    explicit loopback/RFC1918 LAN peers use an isolated ``httpx.AsyncClient`` with
    ``follow_redirects=False`` and ``trust_env=False`` while rejecting link-local metadata IPs.
    """
    import httpx  # noqa: PLC0415

    if transport is not None:
        return httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=timeout_sec,
        )

    parsed = urlsplit(base_url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid mesh peer URL: {base_url!r}")

    host = parsed.hostname.strip().lower().strip("[]")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise ValueError(f"Disallowed link-local/metadata mesh peer IP: {host!r}")
    except ValueError as exc:
        if "Disallowed" in str(exc):
            raise

    if _is_internal_mesh_host(host):
        return httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=timeout_sec,
        )

    from sentinel.utils.network import create_safe_public_async_client  # noqa: PLC0415

    return create_safe_public_async_client(
        timeout=timeout_sec,
        allow_http=(scheme == "http"),
        reject_redirects=True,
    )


def _run_coro_sync(coro: Awaitable[Any], *, timeout_sec: float) -> Any:
    """Execute an async peer RPC safely whether or not an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, coro)
        return future.result(timeout=max(0.5, float(timeout_sec) + 1.0))


def build_authenticated_mesh_vote_rpc(
    peer_urls: dict[str, str],
    *,
    shared_secret: bytes | str,
    timeout_sec: float = 3.0,
    transport: Any | None = None,
) -> VoteRPC:
    """Build an optional HMAC-authenticated HTTP ``VoteRPC`` targeting ``POST /api/mesh/request-vote``."""
    urls = {str(k): str(v).rstrip("/") for k, v in peer_urls.items() if str(v).strip()}
    secret_bytes = (
        shared_secret.encode("utf-8")
        if isinstance(shared_secret, str)
        else bytes(shared_secret)
    )

    def _vote_rpc(
        peer_id: str,
        candidate_id: str,
        term: int,
        fencing_token: int,
    ) -> VoteResponse:
        base_url = urls.get(peer_id)
        if not base_url:
            return VoteResponse(
                voter_id=peer_id,
                term=term,
                vote_granted=False,
                reason="no_peer_url_configured",
            )
        body_bytes = json.dumps(
            {
                "candidate_id": candidate_id,
                "fencing_token": int(fencing_token),
                "term": int(term),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        ts_str = str(int(time.time()))
        sig = compute_mesh_hmac_signature(ts_str, body_bytes, secret=secret_bytes)
        headers = {
            "Content-Type": "application/json",
            MESH_TS_HEADER: ts_str,
            MESH_SIG_HEADER: sig,
        }

        async def _send() -> VoteResponse:
            async with _create_mesh_peer_async_client(
                base_url, timeout_sec=timeout_sec, transport=transport
            ) as client:
                resp = await client.post(
                    f"{base_url}/api/mesh/request-vote",
                    content=body_bytes,
                    headers=headers,
                )
            if resp.status_code != 200:
                return VoteResponse(
                    voter_id=peer_id,
                    term=term,
                    vote_granted=False,
                    reason=f"vote_rpc_http_{resp.status_code}",
                )
            data = resp.json()
            return VoteResponse(
                voter_id=str(data.get("voter_id", peer_id)),
                term=int(data.get("term", term)),
                vote_granted=bool(data.get("vote_granted", False)),
                fencing_token=int(data.get("fencing_token", 0)),
                reason=str(data.get("reason", "")),
            )

        try:
            return _run_coro_sync(_send(), timeout_sec=timeout_sec)
        except Exception as exc:
            logger.debug("Authenticated mesh vote RPC to %s failed: %s", peer_id, exc)
            return VoteResponse(
                voter_id=peer_id,
                term=term,
                vote_granted=False,
                reason=f"vote_rpc_error:{type(exc).__name__}",
            )

    return _vote_rpc


def build_authenticated_mesh_handoff_rpc(
    peer_urls: dict[str, str],
    *,
    shared_secret: bytes | str,
    local_node_id: str | None = None,
    timeout_sec: float = 5.0,
    transport: Any | None = None,
) -> HandoffRPC:
    """Build an optional HMAC-authenticated HTTP ``HandoffRPC`` targeting ``POST /api/mesh/handoff-ack``."""
    urls = {str(k): str(v).rstrip("/") for k, v in peer_urls.items() if str(v).strip()}
    secret_bytes = (
        shared_secret.encode("utf-8")
        if isinstance(shared_secret, str)
        else bytes(shared_secret)
    )

    async def _handoff_rpc(
        target_node_id: str,
        camera_id: int,
        fencing_token: int,
    ) -> bool:
        if local_node_id is not None and target_node_id == local_node_id:
            return True
        base_url = urls.get(target_node_id)
        if not base_url:
            return False
        body_bytes = json.dumps(
            {
                "camera_id": int(camera_id),
                "fencing_token": int(fencing_token),
                "target_node_id": target_node_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        ts_str = str(int(time.time()))
        sig = compute_mesh_hmac_signature(ts_str, body_bytes, secret=secret_bytes)
        headers = {
            "Content-Type": "application/json",
            MESH_TS_HEADER: ts_str,
            MESH_SIG_HEADER: sig,
        }
        async with _create_mesh_peer_async_client(
            base_url, timeout_sec=timeout_sec, transport=transport
        ) as client:
            resp = await client.post(
                f"{base_url}/api/mesh/handoff-ack",
                content=body_bytes,
                headers=headers,
            )
        if resp.status_code != 200:
            return False
        data = resp.json()
        return bool(data.get("acknowledged", False))

    return _handoff_rpc


class MeshRole(str, enum.Enum):
    LEADER = "leader"
    FOLLOWER = "follower"
    CANDIDATE = "candidate"


class StaleFencingTokenError(RuntimeError):
    """Raised when an operation presents a fencing token older than the current epoch."""

    def __init__(
        self,
        message: str,
        *,
        incoming_token: int,
        current_token: int,
        node_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.incoming_token = incoming_token
        self.current_token = current_token
        self.node_id = node_id


@dataclass(frozen=True)
class VoteResponse:
    """Explicit peer response to a quorum-fenced election RequestVote call."""

    voter_id: str
    term: int
    vote_granted: bool
    fencing_token: int = 0
    reason: str = ""


@dataclass
class FailoverReport:
    """Outcome of a two-phase stream handoff evacuation for a failed node."""

    failed_node_id: str
    status: str
    fencing_token: int
    evacuated_leases: list[MeshStreamLease] = field(default_factory=list)
    evacuated_cameras: list[int] = field(default_factory=list)
    failed_handoff_leases: list[MeshStreamLease] = field(default_factory=list)
    failed_handoff_cameras: list[int] = field(default_factory=list)
    handoff_errors: dict[int, str] = field(default_factory=dict)


VoteRPC = Callable[[str, str, int, int], bool | VoteResponse]
HandoffRPC = Callable[[str, int, int], bool | Awaitable[bool]]


class MeshClusterOrchestrator:
    """Coordinates edge mesh clusters using a Quorum-Fenced Leader Lease & Two-Phase Stream Handoff Protocol.

    This protocol does NOT implement replicated state-machine log replication (it is NOT Raft).
    Instead, it enforces:
    - Strict majority quorum over total configured/known cluster membership (``floor(N/2) + 1``)
      via explicit ``RequestVote`` RPCs with durable single-vote-per-term tracking.
    - Monotonic fencing tokens that reject stale leader heartbeats and stale stream-lease writes,
      forcing partitioned former leaders to step down to ``FOLLOWER``.
    - Two-phase camera stream handoff (``pending_handoff -> active | handoff_failed``) requiring
      explicit target-node stream-resumed acknowledgement before reporting evacuation.
    """

    PROTOCOL_NAME = MESH_PROTOCOL_NAME

    def __init__(
        self,
        node_id: str = "sentinel-local-node-01",
        *,
        cluster_members: Iterable[str] | None = None,
        peer_urls: dict[str, str] | None = None,
        expected_cluster_size: int | None = None,
        vote_rpc: VoteRPC | None = None,
        handoff_rpc: HandoffRPC | None = None,
        heartbeat_timeout_sec: float = 10.0,
    ) -> None:
        self.node_id = node_id
        self.protocol = self.PROTOCOL_NAME
        self.role = MeshRole.FOLLOWER
        self.current_term: int = 0
        self.voted_for: str | None = None
        self.leader_id: str | None = None
        self.fencing_token: int = 0
        self.peers: dict[str, dict[str, Any]] = {}
        self.peer_urls: dict[str, str] = {
            str(k): str(v).rstrip("/")
            for k, v in (peer_urls or {}).items()
            if str(k).strip() and str(v).strip()
        }
        self.known_members: set[str] = {node_id}
        if cluster_members is not None:
            self.known_members.update(cluster_members)
        self.known_members.update(self.peer_urls.keys())
        self._configured_cluster_size: int | None = (
            int(expected_cluster_size) if expected_cluster_size is not None else None
        )
        self.heartbeat_timeout_sec = heartbeat_timeout_sec
        self.vote_rpc: VoteRPC | None = vote_rpc
        self.handoff_rpc: HandoffRPC | None = handoff_rpc
        self.last_election_votes: int = 0

    def register_cluster_members(self, member_ids: Iterable[str]) -> None:
        """Register configured cluster member IDs so quorum never shrinks under partitions."""
        self.known_members.update(member_ids)
        self.known_members.add(self.node_id)

    def register_peer_url(self, peer_id: str, base_url: str) -> None:
        """Register a peer's HTTP base URL and ensure it is tracked in cluster membership."""
        clean_id = str(peer_id).strip()
        clean_url = str(base_url).strip().rstrip("/")
        if clean_id:
            self.known_members.add(clean_id)
            if clean_url:
                self.peer_urls[clean_id] = clean_url

    @property
    def total_cluster_nodes(self) -> int:
        """Total configured/known cluster membership (never shrinks when peers go offline)."""
        known_count = len(self.known_members | set(self.peers.keys()) | {self.node_id})
        if self._configured_cluster_size is not None:
            return max(self._configured_cluster_size, known_count)
        return known_count

    @property
    def quorum_size(self) -> int:
        """Strict majority quorum required for leadership: ``floor(N / 2) + 1``."""
        return (self.total_cluster_nodes // 2) + 1

    def validate_fencing_token(
        self,
        lease_or_expected_token: MeshStreamLease | int,
        incoming_token: int,
        *,
        raise_on_stale: bool = True,
    ) -> bool:
        """Validate ``incoming_token`` against an expected/lease token and this node's epoch.

        Any lease update, leader heartbeat, or stream ownership write carrying a stale
        ``incoming_token < effective_floor`` is rejected (raising ``StaleFencingTokenError``
        by default) and forces a stale ``LEADER`` to step down to ``FOLLOWER``.
        """
        expected_token = (
            int(lease_or_expected_token.fencing_token)
            if isinstance(lease_or_expected_token, MeshStreamLease)
            else int(lease_or_expected_token)
        )
        incoming = int(incoming_token)
        effective_floor = max(expected_token, self.fencing_token)

        if incoming < effective_floor:
            if self.role == MeshRole.LEADER:
                self.role = MeshRole.FOLLOWER
                if self.leader_id == self.node_id:
                    self.leader_id = None
            if expected_token > self.fencing_token:
                self.fencing_token = expected_token
            if raise_on_stale:
                raise StaleFencingTokenError(
                    f"Stale fencing token {incoming} rejected (current floor={effective_floor})",
                    incoming_token=incoming,
                    current_token=effective_floor,
                    node_id=self.node_id,
                )
            return False
        return True

    def request_vote(
        self,
        candidate_id: str,
        term: int,
        fencing_token: int = 0,
    ) -> VoteResponse:
        """Handle an explicit peer RequestVote RPC enforcing single-vote-per-term."""
        self.known_members.add(candidate_id)

        if term < self.current_term:
            return VoteResponse(
                voter_id=self.node_id,
                term=self.current_term,
                vote_granted=False,
                fencing_token=self.fencing_token,
                reason=f"stale_term:{term}<{self.current_term}",
            )

        if int(fencing_token) < self.fencing_token:
            return VoteResponse(
                voter_id=self.node_id,
                term=self.current_term,
                vote_granted=False,
                fencing_token=self.fencing_token,
                reason=f"stale_fencing_token:{int(fencing_token)}<{self.fencing_token}",
            )

        if term > self.current_term:
            self.current_term = term
            self.voted_for = None
            if self.role != MeshRole.FOLLOWER:
                self.role = MeshRole.FOLLOWER
                self.leader_id = None

        if self.voted_for is None or self.voted_for == candidate_id:
            self.voted_for = candidate_id
            self.role = MeshRole.FOLLOWER
            return VoteResponse(
                voter_id=self.node_id,
                term=self.current_term,
                vote_granted=True,
                fencing_token=self.fencing_token,
                reason="vote_granted",
            )

        return VoteResponse(
            voter_id=self.node_id,
            term=self.current_term,
            vote_granted=False,
            fencing_token=self.fencing_token,
            reason=f"already_voted_for:{self.voted_for}",
        )

    def record_heartbeat(
        self,
        node_id: str,
        hostname: str,
        ip_address: str,
        port: int,
        capacity: int,
        role: str = "follower",
        term: int = 0,
        fencing_token: int | None = None,
    ) -> None:
        """Record peer heartbeat telemetry and enforce monotonic term/fencing step-down."""
        now = time.time()
        if node_id != self.node_id:
            self.known_members.add(node_id)

        prev_token = int(self.peers.get(node_id, {}).get("fencing_token", 0))
        effective_peer_token = prev_token if fencing_token is None else int(fencing_token)

        if role == MeshRole.LEADER.value:
            # Reject leader heartbeat missing or carrying a stale fencing token.
            if fencing_token is None:
                raise StaleFencingTokenError(
                    f"Rejected leader heartbeat from {node_id}: missing fencing_token",
                    incoming_token=-1,
                    current_token=self.fencing_token,
                    node_id=node_id,
                )
            if fencing_token < self.fencing_token:
                self.peers[node_id] = {
                    "node_id": node_id,
                    "hostname": hostname,
                    "ip_address": ip_address,
                    "port": port,
                    "capacity": capacity,
                    "role": MeshRole.FOLLOWER.value,
                    "term": term,
                    "fencing_token": effective_peer_token,
                    "last_heartbeat": now,
                    "is_alive": True,
                }
                raise StaleFencingTokenError(
                    f"Rejected stale leader heartbeat from {node_id}: "
                    f"fencing_token={fencing_token} < current={self.fencing_token}",
                    incoming_token=fencing_token,
                    current_token=self.fencing_token,
                    node_id=node_id,
                )

            # Accept legitimate newer leader and step down cleanly.
            if term > self.current_term or (
                fencing_token is not None and fencing_token > self.fencing_token
            ):
                if term > self.current_term:
                    self.voted_for = None
                self.current_term = max(self.current_term, term)
                if fencing_token is not None:
                    self.fencing_token = max(self.fencing_token, fencing_token)
                self.role = MeshRole.FOLLOWER
                self.leader_id = node_id
            elif term == self.current_term and (
                fencing_token is None or fencing_token >= self.fencing_token
            ):
                if self.role != MeshRole.LEADER or (
                    fencing_token is not None and fencing_token > self.fencing_token
                ):
                    self.role = MeshRole.FOLLOWER
                    self.leader_id = node_id
                    if fencing_token is not None:
                        self.fencing_token = max(self.fencing_token, fencing_token)
        else:
            # A peer reporting a strictly newer term or fencing epoch forces a stale leader down.
            if term > self.current_term or (
                fencing_token is not None and fencing_token > self.fencing_token
            ):
                if term > self.current_term:
                    self.voted_for = None
                self.current_term = max(self.current_term, term)
                if fencing_token is not None:
                    self.fencing_token = max(self.fencing_token, fencing_token)
                if self.role == MeshRole.LEADER:
                    self.role = MeshRole.FOLLOWER
                    if self.leader_id == self.node_id:
                        self.leader_id = None

        self.peers[node_id] = {
            "node_id": node_id,
            "hostname": hostname,
            "ip_address": ip_address,
            "port": port,
            "capacity": capacity,
            "role": role,
            "term": term,
            "fencing_token": effective_peer_token,
            "last_heartbeat": now,
            "is_alive": True,
        }

    def get_healthy_nodes(self) -> list[dict[str, Any]]:
        """Return list of active, responding cluster peer nodes."""
        now = time.time()
        healthy = []
        for info in self.peers.values():
            if (now - info["last_heartbeat"]) <= self.heartbeat_timeout_sec:
                info["is_alive"] = True
                healthy.append(info)
            else:
                info["is_alive"] = False
        return healthy

    def start_election(
        self,
        vote_rpc: VoteRPC | None = None,
    ) -> tuple[bool, str]:
        """Trigger a quorum-fenced leader lease election using explicit RequestVote grants."""
        rpc = vote_rpc if vote_rpc is not None else self.vote_rpc

        self.role = MeshRole.CANDIDATE
        self.current_term += 1
        self.voted_for = self.node_id
        self.leader_id = None

        voters: set[str] = {self.node_id}
        max_observed_token = self.fencing_token
        total_nodes = self.total_cluster_nodes
        required_quorum = self.quorum_size

        peer_ids = sorted((self.known_members | set(self.peers.keys())) - {self.node_id})

        if rpc is not None:
            for peer_id in peer_ids:
                try:
                    resp = rpc(peer_id, self.node_id, self.current_term, self.fencing_token)
                except Exception as exc:
                    logger.debug(
                        "RequestVote to peer %s failed in term %d: %s",
                        peer_id,
                        self.current_term,
                        exc,
                    )
                    continue

                if isinstance(resp, VoteResponse):
                    if resp.term > self.current_term:
                        self.current_term = resp.term
                        self.voted_for = None
                        self.role = MeshRole.FOLLOWER
                        self.leader_id = None
                        self.fencing_token = max(self.fencing_token, resp.fencing_token)
                        self.last_election_votes = len(voters)
                        return (
                            False,
                            f"Election aborted: peer {peer_id} reported higher term {resp.term}",
                        )
                    max_observed_token = max(max_observed_token, resp.fencing_token)
                    if resp.vote_granted:
                        voters.add(peer_id)
                elif bool(resp):
                    voters.add(peer_id)

        self.last_election_votes = len(voters)

        if len(voters) >= required_quorum:
            self.role = MeshRole.LEADER
            self.leader_id = self.node_id
            self.fencing_token = max(self.fencing_token, max_observed_token) + 1
            return (
                True,
                f"Node {self.node_id} elected as LEADER for term {self.current_term} "
                f"(votes={len(voters)}/{required_quorum}, cluster={total_nodes}, "
                f"fencing_token={self.fencing_token})",
            )

        self.role = MeshRole.FOLLOWER
        self.leader_id = None
        return (
            False,
            f"Election failed: received {len(voters)}/{required_quorum} required quorum votes "
            f"(cluster={total_nodes})",
        )

    async def load_election_state(self, db: AsyncSession, tenant_id: int) -> MeshNode | None:
        """Load durable election term, vote, fencing token, and cluster membership from DB."""
        res = await db.execute(select(MeshNode).where(MeshNode.tenant_id == tenant_id))
        rows = res.scalars().all()
        local_row: MeshNode | None = None
        for row in rows:
            self.known_members.add(row.node_id)
            if row.node_id == self.node_id:
                local_row = row
                if row.current_term > self.current_term:
                    self.current_term = row.current_term
                    self.voted_for = row.voted_for
                elif row.current_term == self.current_term and self.voted_for is None:
                    self.voted_for = row.voted_for
                self.fencing_token = max(self.fencing_token, row.fencing_token)
        return local_row

    async def sync_nodes_to_db(self, db: AsyncSession, tenant_id: int) -> list[MeshNode]:
        """Synchronize in-memory peer registry and durable election/fencing state to DB."""
        now_dt = datetime.now(timezone.utc)
        persisted = []

        nodes_to_sync: list[dict[str, Any]] = [
            {
                "node_id": self.node_id,
                "hostname": "local-appliance",
                "ip_address": "127.0.0.1",
                "port": 8000,
                "capacity": 8,
                "role": self.role.value,
                "term": self.current_term,
                "voted_for": self.voted_for,
                "fencing_token": self.fencing_token,
                "is_alive": True,
            }
        ]
        nodes_to_sync.extend(self.peers.values())

        for item in nodes_to_sync:
            res = await db.execute(
                select(MeshNode).where(
                    MeshNode.tenant_id == tenant_id,
                    MeshNode.node_id == item["node_id"],
                )
            )
            node = res.scalar_one_or_none()
            item_term = int(item.get("term", 0))
            item_token = int(item.get("fencing_token", 0))
            if node is None:
                node = MeshNode(
                    tenant_id=tenant_id,
                    node_id=item["node_id"],
                    hostname=item["hostname"],
                    ip_address=item["ip_address"],
                    port=item["port"],
                    role=item.get("role", "follower"),
                    current_term=item_term,
                    voted_for=item.get("voted_for"),
                    fencing_token=item_token,
                    capacity_streams=item.get("capacity", 8),
                    is_active=item.get("is_alive", True),
                    last_heartbeat_at=now_dt,
                )
                db.add(node)
            else:
                node.role = item.get("role", node.role)
                node.current_term = max(node.current_term or 0, item_term)
                node.fencing_token = max(node.fencing_token or 0, item_token)
                if item["node_id"] == self.node_id:
                    node.voted_for = self.voted_for
                node.is_active = item.get("is_alive", True)
                node.last_heartbeat_at = now_dt
            persisted.append(node)

        await db.commit()
        return persisted

    async def update_stream_lease(
        self,
        db: AsyncSession,
        tenant_id: int,
        camera_id: int,
        target_node_id: str,
        *,
        fencing_token: int | None = None,
        is_failover_active: bool = False,
    ) -> MeshStreamLease:
        """Update a single camera stream lease with strict monotonic fencing-token enforcement."""
        incoming_token = self.fencing_token if fencing_token is None else int(fencing_token)
        self.validate_fencing_token(self.fencing_token, incoming_token)

        lease_res = await db.execute(
            select(MeshStreamLease).where(
                MeshStreamLease.tenant_id == tenant_id,
                MeshStreamLease.camera_id == camera_id,
            )
        )
        lease = lease_res.scalar_one_or_none()
        now_dt = datetime.now(timezone.utc)

        if lease is None:
            lease = MeshStreamLease(
                tenant_id=tenant_id,
                camera_id=camera_id,
                assigned_node_id=target_node_id,
                primary_node_id=target_node_id,
                is_failover_active=is_failover_active,
                fencing_token=incoming_token,
                handoff_status=HANDOFF_STATUS_ACTIVE,
                handoff_target_node_id=None,
                handoff_acked_at=now_dt,
                lease_updated_at=now_dt,
            )
            db.add(lease)
        else:
            self.validate_fencing_token(lease, incoming_token)
            lease.assigned_node_id = target_node_id
            lease.is_failover_active = is_failover_active
            lease.fencing_token = incoming_token
            lease.handoff_status = HANDOFF_STATUS_ACTIVE
            lease.handoff_target_node_id = None
            lease.handoff_acked_at = now_dt
            lease.lease_updated_at = now_dt

        await db.commit()
        return lease

    async def rebalance_leases(
        self,
        db: AsyncSession,
        tenant_id: int,
        *,
        fencing_token: int | None = None,
    ) -> list[MeshStreamLease]:
        """Distribute all tenant cameras across healthy cluster nodes with fencing validation."""
        incoming_token = self.fencing_token if fencing_token is None else int(fencing_token)
        self.validate_fencing_token(self.fencing_token, incoming_token)

        cam_res = await db.execute(
            select(Camera).where(
                Camera.tenant_id == tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
        cameras = cam_res.scalars().all()
        if not cameras:
            return []

        node_res = await db.execute(
            select(MeshNode).where(
                MeshNode.tenant_id == tenant_id,
                MeshNode.is_active == True,  # noqa: E712
            )
        )
        active_nodes = node_res.scalars().all()
        if not active_nodes:
            default_node = MeshNode(
                tenant_id=tenant_id,
                node_id=self.node_id,
                hostname="local-appliance",
                ip_address="127.0.0.1",
                port=8000,
                role=self.role.value,
                current_term=self.current_term,
                voted_for=self.voted_for,
                fencing_token=self.fencing_token,
                capacity_streams=8,
                is_active=True,
            )
            db.add(default_node)
            await db.flush()
            active_nodes = [default_node]

        assigned_leases = []
        node_cycle = list(active_nodes)
        now_dt = datetime.now(timezone.utc)

        for i, cam in enumerate(cameras):
            target_node = node_cycle[i % len(node_cycle)]

            lease_res = await db.execute(
                select(MeshStreamLease).where(
                    MeshStreamLease.tenant_id == tenant_id,
                    MeshStreamLease.camera_id == cam.id,
                )
            )
            lease = lease_res.scalar_one_or_none()
            if lease is None:
                lease = MeshStreamLease(
                    tenant_id=tenant_id,
                    camera_id=cam.id,
                    assigned_node_id=target_node.node_id,
                    primary_node_id=target_node.node_id,
                    is_failover_active=False,
                    fencing_token=incoming_token,
                    handoff_status=HANDOFF_STATUS_ACTIVE,
                    handoff_target_node_id=None,
                    handoff_acked_at=now_dt,
                    lease_updated_at=now_dt,
                )
                db.add(lease)
            else:
                self.validate_fencing_token(lease, incoming_token)
                lease.assigned_node_id = target_node.node_id
                lease.fencing_token = incoming_token
                lease.handoff_status = HANDOFF_STATUS_ACTIVE
                lease.handoff_target_node_id = None
                lease.lease_updated_at = now_dt
            assigned_leases.append(lease)

        await db.commit()
        return assigned_leases

    async def _dispatch_handoff_rpc(
        self,
        target_node_id: str,
        camera_id: int,
        fencing_token: int,
        *,
        handoff_rpc: HandoffRPC | None,
        timeout_sec: float,
    ) -> tuple[bool, str | None]:
        """Dispatch phase-2 stream handoff RPC to target peer with bounded ACK timeout."""
        rpc = handoff_rpc if handoff_rpc is not None else self.handoff_rpc
        if rpc is None:
            if target_node_id == self.node_id:
                return True, None
            return False, "no_handoff_transport_configured"

        try:
            res = rpc(target_node_id, camera_id, fencing_token)
            if inspect.isawaitable(res):
                acked = bool(await asyncio.wait_for(res, timeout=timeout_sec))
            else:
                acked = bool(res)
        except asyncio.TimeoutError:
            return False, "handoff_ack_timeout"
        except Exception as exc:
            return False, f"handoff_rpc_error:{type(exc).__name__}"

        if acked:
            return True, None
        return False, "target_rejected_handoff"

    async def failover_node(
        self,
        db: AsyncSession,
        tenant_id: int,
        failed_node_id: str,
        *,
        handoff_rpc: HandoffRPC | None = None,
        handoff_timeout_sec: float = 5.0,
        fencing_token: int | None = None,
    ) -> FailoverReport:
        """Evacuate camera stream leases from a failed node using two-phase handoff with ACK.

        Phase 1: Mark each orphaned lease ``pending_handoff``, record ``handoff_target_node_id``,
                 and bump ``fencing_token`` monotonically.
        Phase 2: Dispatch handoff RPC to target peer and wait for explicit stream-resumed ACK.
                 - On ACK: commit ``assigned_node_id = target``, ``handoff_status = 'active'``,
                   ``handoff_acked_at = now`` and report in ``evacuated_cameras``.
                 - On timeout/rejection/error: mark ``handoff_status = 'handoff_failed'``,
                   preserve ownership (never falsely reporting evacuation), and report in
                   ``failed_handoff_cameras``.
        """
        effective_incoming = self.fencing_token if fencing_token is None else int(fencing_token)
        self.validate_fencing_token(self.fencing_token, effective_incoming)

        # Mark failed node inactive (membership remains tracked for quorum safety).
        node_res = await db.execute(
            select(MeshNode).where(
                MeshNode.tenant_id == tenant_id,
                MeshNode.node_id == failed_node_id,
            )
        )
        failed_node = node_res.scalar_one_or_none()
        if failed_node is not None:
            failed_node.is_active = False

        if failed_node_id in self.peers:
            self.peers[failed_node_id]["is_alive"] = False

        # Find healthy fallback nodes.
        healthy_res = await db.execute(
            select(MeshNode).where(
                MeshNode.tenant_id == tenant_id,
                MeshNode.node_id != failed_node_id,
                MeshNode.is_active == True,  # noqa: E712
            )
        )
        fallback_nodes = list(healthy_res.scalars().all())
        if not fallback_nodes:
            default_fallback = MeshNode(
                tenant_id=tenant_id,
                node_id=self.node_id,
                hostname="local-appliance",
                ip_address="127.0.0.1",
                port=8000,
                role=self.role.value,
                current_term=self.current_term,
                voted_for=self.voted_for,
                fencing_token=self.fencing_token,
                capacity_streams=8,
                is_active=True,
            )
            db.add(default_fallback)
            await db.flush()
            fallback_nodes = [default_fallback]

        lease_res = await db.execute(
            select(MeshStreamLease).where(
                MeshStreamLease.tenant_id == tenant_id,
                MeshStreamLease.assigned_node_id == failed_node_id,
            )
        )
        orphaned_leases = list(lease_res.scalars().all())

        evacuated_leases: list[MeshStreamLease] = []
        evacuated_cameras: list[int] = []
        failed_handoff_leases: list[MeshStreamLease] = []
        failed_handoff_cameras: list[int] = []
        handoff_errors: dict[int, str] = {}

        for i, lease in enumerate(orphaned_leases):
            self.validate_fencing_token(lease, effective_incoming)

            target = fallback_nodes[i % len(fallback_nodes)]
            next_token = max(self.fencing_token, lease.fencing_token, effective_incoming) + 1
            self.fencing_token = next_token
            effective_incoming = next_token

            # Phase 1: durably record pending_handoff with bumped fencing token before RPC.
            phase1_now = datetime.now(timezone.utc)
            lease.fencing_token = next_token
            lease.handoff_status = HANDOFF_STATUS_PENDING
            lease.handoff_target_node_id = target.node_id
            lease.handoff_acked_at = None
            lease.lease_updated_at = phase1_now
            await db.commit()

            # Phase 2: dispatch handoff command and wait for explicit target ACK.
            acked, err_reason = await self._dispatch_handoff_rpc(
                target.node_id,
                lease.camera_id,
                next_token,
                handoff_rpc=handoff_rpc,
                timeout_sec=handoff_timeout_sec,
            )
            phase2_now = datetime.now(timezone.utc)
            if acked:
                lease.assigned_node_id = target.node_id
                lease.is_failover_active = True
                lease.handoff_status = HANDOFF_STATUS_ACTIVE
                lease.handoff_acked_at = phase2_now
                lease.lease_updated_at = phase2_now
                evacuated_leases.append(lease)
                evacuated_cameras.append(lease.camera_id)
            else:
                lease.handoff_status = HANDOFF_STATUS_FAILED
                lease.handoff_acked_at = None
                lease.lease_updated_at = phase2_now
                failed_handoff_leases.append(lease)
                failed_handoff_cameras.append(lease.camera_id)
                handoff_errors[lease.camera_id] = err_reason or HANDOFF_STATUS_FAILED

            await db.commit()

        # Persist updated fencing token on local MeshNode row if present.
        local_res = await db.execute(
            select(MeshNode).where(
                MeshNode.tenant_id == tenant_id,
                MeshNode.node_id == self.node_id,
            )
        )
        local_node = local_res.scalar_one_or_none()
        if local_node is not None:
            local_node.fencing_token = max(local_node.fencing_token or 0, self.fencing_token)
            local_node.current_term = max(local_node.current_term or 0, self.current_term)
            await db.commit()

        if failed_handoff_cameras and evacuated_cameras:
            overall_status = "partial"
        elif failed_handoff_cameras:
            overall_status = HANDOFF_STATUS_FAILED
        else:
            overall_status = "completed"

        return FailoverReport(
            failed_node_id=failed_node_id,
            status=overall_status,
            fencing_token=self.fencing_token,
            evacuated_leases=evacuated_leases,
            evacuated_cameras=evacuated_cameras,
            failed_handoff_leases=failed_handoff_leases,
            failed_handoff_cameras=failed_handoff_cameras,
            handoff_errors=handoff_errors,
        )


# Tenant-isolated mesh orchestrator registry (prevents cross-tenant peer leakage).
_TENANT_ORCHESTRATORS: OrderedDict[int, MeshClusterOrchestrator] = OrderedDict()
_ORCHESTRATOR_LOCK = threading.Lock()
MAX_TENANT_ORCHESTRATORS = 256


def get_tenant_mesh_orchestrator(tenant_id: int) -> MeshClusterOrchestrator:
    """Return an isolated ``MeshClusterOrchestrator`` scoped strictly to ``tenant_id``.

    Populates initial cluster membership from ``SENTINEL_MESH_PEERS`` (matching
    ``sentinel/capabilities.py``). When peer HTTP URLs AND ``SENTINEL_MESH_SHARED_SECRET``
    are configured, wires HMAC-authenticated HTTP ``vote_rpc`` and ``handoff_rpc`` helpers;
    otherwise leaves transport unset (fail-closed ``no_handoff_transport_configured``).
    """
    tid = int(tenant_id)
    with _ORCHESTRATOR_LOCK:
        orch = _TENANT_ORCHESTRATORS.get(tid)
        if orch is None:
            while len(_TENANT_ORCHESTRATORS) >= MAX_TENANT_ORCHESTRATORS:
                _TENANT_ORCHESTRATORS.popitem(last=False)
            node_id = f"sentinel-t{tid}-node-01"
            peer_ids, peer_urls = parse_mesh_peers_env()
            shared_secret = (os.environ.get("SENTINEL_MESH_SHARED_SECRET") or "").strip()
            vote_rpc: VoteRPC | None = None
            handoff_rpc: HandoffRPC | None = None
            if peer_urls and shared_secret:
                vote_rpc = build_authenticated_mesh_vote_rpc(
                    peer_urls,
                    shared_secret=shared_secret,
                )
                handoff_rpc = build_authenticated_mesh_handoff_rpc(
                    peer_urls,
                    shared_secret=shared_secret,
                    local_node_id=node_id,
                )
            orch = MeshClusterOrchestrator(
                node_id=node_id,
                cluster_members=peer_ids,
                peer_urls=peer_urls,
                vote_rpc=vote_rpc,
                handoff_rpc=handoff_rpc,
            )
            _TENANT_ORCHESTRATORS[tid] = orch
        else:
            _TENANT_ORCHESTRATORS.move_to_end(tid)
        return orch


def reset_tenant_mesh_orchestrator(tenant_id: int | None = None) -> None:
    """Reset cached tenant mesh orchestrator(s) (intended for test isolation)."""
    with _ORCHESTRATOR_LOCK:
        if tenant_id is None:
            _TENANT_ORCHESTRATORS.clear()
        else:
            _TENANT_ORCHESTRATORS.pop(int(tenant_id), None)


# Global Mesh Orchestrator Singleton (retained for internal single-node helpers)
global_mesh_orchestrator = MeshClusterOrchestrator()
