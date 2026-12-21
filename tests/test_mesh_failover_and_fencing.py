"""Rank 34 tests: quorum-fenced leader leases, partition safety, fencing tokens, two-phase handoff & Migration 029."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sentinel.api.mesh import MESH_SIG_HEADER, MESH_TS_HEADER, compute_mesh_signature
from sentinel.mesh.orchestrator import (
    HANDOFF_STATUS_ACTIVE,
    HANDOFF_STATUS_FAILED,
    HANDOFF_STATUS_PENDING,
    MESH_PROTOCOL_NAME,
    MeshClusterOrchestrator,
    MeshRole,
    StaleFencingTokenError,
    build_authenticated_mesh_handoff_rpc,
    build_authenticated_mesh_vote_rpc,
    get_tenant_mesh_orchestrator,
    parse_mesh_peers_env,
    reset_tenant_mesh_orchestrator,
)
from sentinel.migrations.runner import (
    MIGRATION_VERSIONS,
    _migrate_029_mesh_fencing_and_handoff,
    run_migrations,
)
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.tenant import Tenant


def _make_partitioned_cluster(
    node_ids: list[str],
    partitions: list[set[str]],
) -> dict[str, MeshClusterOrchestrator]:
    """Build a simulated cluster where nodes can only reach peers inside their own partition."""
    nodes = {
        nid: MeshClusterOrchestrator(node_id=nid, cluster_members=node_ids)
        for nid in node_ids
    }

    def can_reach(src: str, dst: str) -> bool:
        return any(src in part and dst in part for part in partitions)

    for nid, orch in nodes.items():
        def _make_rpc(source_id: str):
            def _rpc(peer_id: str, candidate_id: str, term: int, token: int):
                if not can_reach(source_id, peer_id):
                    raise ConnectionError(f"Network partition between {source_id} and {peer_id}")
                return nodes[peer_id].request_vote(candidate_id, term, token)

            return _rpc

        orch.vote_rpc = _make_rpc(nid)

    return nodes


def test_three_node_partition_split_brain_safety_and_heal():
    """3-node cluster partitioned into {A} vs {B, C}: minority cannot lead, majority elects B, A steps down on heal."""
    nodes = _make_partitioned_cluster(["A", "B", "C"], [{"A"}, {"B", "C"}])
    node_a, node_b, node_c = nodes["A"], nodes["B"], nodes["C"]

    for n in (node_a, node_b, node_c):
        assert n.role == MeshRole.FOLLOWER
        assert n.total_cluster_nodes == 3
        assert n.quorum_size == 2

    # Isolated minority {A} attempts election: gets only 1 self-vote < quorum 2.
    won_a, msg_a = node_a.start_election()
    assert won_a is False
    assert node_a.role != MeshRole.LEADER
    assert node_a.leader_id is None
    assert node_a.last_election_votes == 1
    assert "1/2" in msg_a

    # Majority partition {B, C} elects B with 2/2 quorum votes.
    won_b, _ = node_b.start_election()
    assert won_b is True
    assert node_b.role == MeshRole.LEADER
    assert node_b.leader_id == "B"
    assert node_b.current_term == 1
    assert node_b.fencing_token == 1
    assert node_b.last_election_votes == 2
    assert node_c.voted_for == "B"

    # Simulate A previously holding stale leadership (term=1, fencing_token=1) while B advances to term=2, token=2.
    node_a.role = MeshRole.LEADER
    node_a.leader_id = "A"
    node_a.current_term = 1
    node_a.fencing_token = 1

    # B re-elects with C in term=2 -> fencing_token advances to 2.
    won_b2, _ = node_b.start_election()
    assert won_b2 is True
    assert node_b.current_term == 2
    assert node_b.fencing_token == 2

    # Partition heals: stale leader A sends leader heartbeat (term=1, fencing_token=1) to B -> REJECTED!
    with pytest.raises(StaleFencingTokenError):
        node_b.record_heartbeat(
            node_id="A",
            hostname="node-a",
            ip_address="10.0.0.1",
            port=8000,
            capacity=8,
            role="leader",
            term=node_a.current_term,
            fencing_token=node_a.fencing_token,
        )
    assert node_b.role == MeshRole.LEADER
    assert node_b.leader_id == "B"

    # When A receives leader heartbeat from B (term=2, fencing_token=2), A steps down cleanly.
    node_a.record_heartbeat(
        node_id="B",
        hostname="node-b",
        ip_address="10.0.0.2",
        port=8000,
        capacity=8,
        role="leader",
        term=node_b.current_term,
        fencing_token=node_b.fencing_token,
    )
    assert node_a.role == MeshRole.FOLLOWER
    assert node_a.leader_id == "B"
    assert node_a.current_term == 2
    assert node_a.fencing_token == 2


def test_five_node_partition_minority_two_cannot_elect_leader():
    """5-node cluster partitioned {A, B} vs {C, D, E}: {A, B} stays minority (2 < 3), {C, D, E} elects C (3 >= 3)."""
    nodes = _make_partitioned_cluster(["A", "B", "C", "D", "E"], [{"A", "B"}, {"C", "D", "E"}])
    node_a, node_b = nodes["A"], nodes["B"]
    node_c, node_d, node_e = nodes["C"], nodes["D"], nodes["E"]

    # Even with active healthy heartbeats between A and B, total_cluster_nodes remains 5 (quorum=3).
    node_a.record_heartbeat(
        node_id="B", hostname="node-b", ip_address="10.0.0.2", port=8000, capacity=8, role="follower", term=0
    )
    node_b.record_heartbeat(
        node_id="A", hostname="node-a", ip_address="10.0.0.1", port=8000, capacity=8, role="follower", term=0
    )
    assert len(node_a.get_healthy_nodes()) == 1
    assert node_a.total_cluster_nodes == 5
    assert node_a.quorum_size == 3

    # Minority partition {A, B} can only gather 2 votes < 3 -> MUST NOT become LEADER.
    won_a, _ = node_a.start_election()
    assert won_a is False
    assert node_a.role != MeshRole.LEADER
    assert node_a.last_election_votes == 2

    won_b, _ = node_b.start_election()
    assert won_b is False
    assert node_b.role != MeshRole.LEADER
    assert node_b.last_election_votes == 2

    # Majority partition {C, D, E} gathers 3 votes >= 3 -> C becomes LEADER.
    won_c, _ = node_c.start_election()
    assert won_c is True
    assert node_c.role == MeshRole.LEADER
    assert node_c.leader_id == "C"
    assert node_c.last_election_votes == 3
    assert node_c.fencing_token == 1
    assert node_d.voted_for == "C"
    assert node_e.voted_for == "C"


def test_single_vote_per_term_invariant():
    """Peer C grants vote to B in term=2 and rejects competing candidate D in term=2."""
    peer_c = MeshClusterOrchestrator(node_id="C", cluster_members=["B", "C", "D"])

    # Grant vote to B in term=2.
    resp_b = peer_c.request_vote(candidate_id="B", term=2)
    assert resp_b.vote_granted is True
    assert resp_b.term == 2
    assert peer_c.current_term == 2
    assert peer_c.voted_for == "B"

    # Competing candidate D in the same term=2 MUST be rejected.
    resp_d = peer_c.request_vote(candidate_id="D", term=2)
    assert resp_d.vote_granted is False
    assert resp_d.term == 2
    assert resp_d.reason == "already_voted_for:B"
    assert peer_c.voted_for == "B"

    # Stale term=1 request MUST be rejected.
    resp_stale = peer_c.request_vote(candidate_id="D", term=1)
    assert resp_stale.vote_granted is False
    assert resp_stale.reason == "stale_term:1<2"

    # Idempotent retry by B in term=2 is allowed.
    resp_b_retry = peer_c.request_vote(candidate_id="B", term=2)
    assert resp_b_retry.vote_granted is True

    # Higher term=3 clears prior vote and grants vote to D.
    resp_d_t3 = peer_c.request_vote(candidate_id="D", term=3)
    assert resp_d_t3.vote_granted is True
    assert peer_c.current_term == 3
    assert peer_c.voted_for == "D"


@pytest.mark.asyncio
async def test_stale_fencing_token_rejected_on_lease_update(tmp_path: Path):
    """Old leader with fencing_token=1 cannot overwrite lease held by new leader with fencing_token=2."""
    db_path = tmp_path / "fencing.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Mesh Site", slug="mesh-site")
            session.add(tenant)
            await session.flush()
            cam = Camera(
                id=10,
                tenant_id=1,
                name="Dock Cam",
                source_type="rtsp",
                source_uri="rtsp://10.0.0.10:554/stream",
            )
            session.add(cam)
            await session.commit()

            old_leader = MeshClusterOrchestrator(node_id="A", cluster_members=["A", "B", "C"])
            old_leader.role = MeshRole.LEADER
            old_leader.leader_id = "A"
            old_leader.current_term = 1
            old_leader.fencing_token = 1

            new_leader = MeshClusterOrchestrator(node_id="B", cluster_members=["A", "B", "C"])
            new_leader.role = MeshRole.LEADER
            new_leader.leader_id = "B"
            new_leader.current_term = 2
            new_leader.fencing_token = 2

            # New leader writes lease at fencing_token=2.
            lease = await new_leader.update_stream_lease(
                session, tenant_id=1, camera_id=10, target_node_id="B"
            )
            assert lease.assigned_node_id == "B"
            assert lease.fencing_token == 2

            # Old leader attempts lease update at stale fencing_token=1 -> REJECTED + forced step-down!
            with pytest.raises(StaleFencingTokenError) as exc_info:
                await old_leader.update_stream_lease(
                    session, tenant_id=1, camera_id=10, target_node_id="A"
                )
            assert exc_info.value.incoming_token == 1
            assert exc_info.value.current_token == 2
            assert old_leader.role == MeshRole.FOLLOWER
            assert old_leader.leader_id is None
            assert old_leader.fencing_token == 2

            # Direct validate_fencing_token also rejects stale token 1 against lease token 2.
            with pytest.raises(StaleFencingTokenError):
                new_leader.validate_fencing_token(lease, 1)
            assert new_leader.validate_fencing_token(lease, 2) is True

            # DB lease remains intact and owned by B at token=2.
            refreshed = await session.scalar(
                select(MeshStreamLease).where(MeshStreamLease.camera_id == 10)
            )
            assert refreshed is not None
            assert refreshed.assigned_node_id == "B"
            assert refreshed.fencing_token == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_two_phase_stream_handoff_ack_failure_timeout_and_partial(tmp_path: Path):
    """Prove two-phase stream handoff: ACK commits active; reject/timeout marks handoff_failed (not evacuated)."""
    db_path = tmp_path / "handoff.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Handoff Site", slug="handoff-site")
            session.add(tenant)
            await session.flush()

            cams = [
                Camera(
                    id=101,
                    tenant_id=1,
                    name="Cam 101",
                    source_type="rtsp",
                    source_uri="rtsp://10.0.0.101:554/live",
                ),
                Camera(
                    id=102,
                    tenant_id=1,
                    name="Cam 102",
                    source_type="rtsp",
                    source_uri="rtsp://10.0.0.102:554/live",
                ),
            ]
            session.add_all(cams)
            session.add_all(
                [
                    MeshNode(
                        tenant_id=1,
                        node_id="node-leader",
                        hostname="leader",
                        ip_address="10.0.0.1",
                        port=8000,
                        role="leader",
                        is_active=True,
                    ),
                    MeshNode(
                        tenant_id=1,
                        node_id="node-failed",
                        hostname="failed",
                        ip_address="10.0.0.2",
                        port=8000,
                        role="follower",
                        is_active=True,
                    ),
                    MeshNode(
                        tenant_id=1,
                        node_id="node-standby",
                        hostname="standby",
                        ip_address="10.0.0.3",
                        port=8000,
                        role="follower",
                        is_active=True,
                    ),
                ]
            )
            session.add_all(
                [
                    MeshStreamLease(
                        tenant_id=1,
                        camera_id=101,
                        assigned_node_id="node-failed",
                        primary_node_id="node-failed",
                        fencing_token=1,
                        handoff_status=HANDOFF_STATUS_ACTIVE,
                    ),
                    MeshStreamLease(
                        tenant_id=1,
                        camera_id=102,
                        assigned_node_id="node-failed",
                        primary_node_id="node-failed",
                        fencing_token=1,
                        handoff_status=HANDOFF_STATUS_ACTIVE,
                    ),
                ]
            )
            await session.commit()

            orch = MeshClusterOrchestrator(
                node_id="node-leader",
                cluster_members=["node-leader", "node-failed", "node-standby"],
            )
            orch.role = MeshRole.LEADER
            orch.leader_id = "node-leader"
            orch.current_term = 1
            orch.fencing_token = 1

            # (i) Responsive target ACKs -> observe Phase 1 pending_handoff persisted before ACK!
            observed_phase1: list[tuple[int, str, int]] = []

            async def ack_handoff_rpc(target_id: str, camera_id: int, token: int) -> bool:
                async for verify_sess in get_session(engine):
                    row = await verify_sess.scalar(
                        select(MeshStreamLease).where(MeshStreamLease.camera_id == camera_id)
                    )
                    assert row is not None
                    observed_phase1.append((camera_id, row.handoff_status, row.fencing_token))
                    assert row.handoff_target_node_id == target_id
                return True

            report_ok = await orch.failover_node(
                session,
                tenant_id=1,
                failed_node_id="node-failed",
                handoff_rpc=ack_handoff_rpc,
            )
            assert report_ok.status == "completed"
            assert sorted(report_ok.evacuated_cameras) == [101, 102]
            assert report_ok.failed_handoff_cameras == []
            assert all(status == HANDOFF_STATUS_PENDING for _, status, _ in observed_phase1)
            assert observed_phase1[0][2] == 2
            assert observed_phase1[1][2] == 3

            for cam_id in (101, 102):
                row = await session.scalar(
                    select(MeshStreamLease).where(MeshStreamLease.camera_id == cam_id)
                )
                assert row is not None
                assert row.handoff_status == HANDOFF_STATUS_ACTIVE
                assert row.handoff_acked_at is not None
                assert row.assigned_node_id in {"node-leader", "node-standby"}
                assert row.is_failover_active is True

            # (ii) Unresponsive / timing-out target -> MUST mark handoff_failed and NOT count as evacuated!
            # Move cam 101 & 102 onto node-standby, then fail node-standby with timeout/rejection RPC.
            for cam_id in (101, 102):
                row = await session.scalar(
                    select(MeshStreamLease).where(MeshStreamLease.camera_id == cam_id)
                )
                assert row is not None
                row.assigned_node_id = "node-standby"
            await session.commit()

            async def timeout_handoff_rpc(_target_id: str, _camera_id: int, _token: int) -> bool:
                await asyncio.sleep(0.2)
                return True

            report_fail = await orch.failover_node(
                session,
                tenant_id=1,
                failed_node_id="node-standby",
                handoff_rpc=timeout_handoff_rpc,
                handoff_timeout_sec=0.02,
            )
            assert report_fail.status == HANDOFF_STATUS_FAILED
            assert report_fail.evacuated_cameras == []
            assert sorted(report_fail.failed_handoff_cameras) == [101, 102]
            assert report_fail.handoff_errors[101] == "handoff_ack_timeout"
            assert report_fail.handoff_errors[102] == "handoff_ack_timeout"

            for cam_id in (101, 102):
                row = await session.scalar(
                    select(MeshStreamLease).where(MeshStreamLease.camera_id == cam_id)
                )
                assert row is not None
                assert row.handoff_status == HANDOFF_STATUS_FAILED
                assert row.handoff_acked_at is None
                # Ownership was NOT falsely reassigned away from failed node.
                assert row.assigned_node_id == "node-standby"

            # (iii) Partial failover: cam 101 ACKs, cam 102 rejects -> status == "partial".
            def partial_rpc(_target_id: str, camera_id: int, _token: int) -> bool:
                return camera_id == 101

            report_partial = await orch.failover_node(
                session,
                tenant_id=1,
                failed_node_id="node-standby",
                handoff_rpc=partial_rpc,
            )
            assert report_partial.status == "partial"
            assert report_partial.evacuated_cameras == [101]
            assert report_partial.failed_handoff_cameras == [102]
            assert report_partial.handoff_errors[102] == "target_rejected_handoff"

            # (iv) Remote fallback target with NO handoff_rpc configured fails closed (never pretends remote ACKed).
            # Reactivate node-standby and fail node-leader so fallback target is remote node-standby.
            standby_row = await session.scalar(
                select(MeshNode).where(MeshNode.node_id == "node-standby")
            )
            assert standby_row is not None
            standby_row.is_active = True
            cam101_lease = await session.scalar(
                select(MeshStreamLease).where(MeshStreamLease.camera_id == 101)
            )
            assert cam101_lease is not None
            cam101_lease.assigned_node_id = "node-leader"
            await session.commit()

            report_no_rpc = await orch.failover_node(
                session,
                tenant_id=1,
                failed_node_id="node-leader",
                handoff_rpc=None,
            )
            assert report_no_rpc.status == HANDOFF_STATUS_FAILED
            assert report_no_rpc.evacuated_cameras == []
            assert report_no_rpc.failed_handoff_cameras == [101]
            assert report_no_rpc.handoff_errors[101] == "no_handoff_transport_configured"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_failover_uses_orch_peers_and_rejects_stale_heartbeat(authed_client):
    """Verify mesh.py:301 fix (orch.peers instead of _nodes), /api/mesh/status, /request-vote & stale 409."""
    reset_tenant_mesh_orchestrator()
    try:
        orch = get_tenant_mesh_orchestrator(1)
        # Register an in-memory-only peer (NOT in DB) -> failover must find it via orch.peers (NOT 404!).
        orch.record_heartbeat(
            node_id="inmem-peer-99",
            hostname="inmem-host",
            ip_address="10.99.0.99",
            port=8000,
            capacity=4,
            role="follower",
            term=1,
        )
        fo_inmem = await authed_client.post(
            "/api/mesh/failover",
            json={"failed_node_id": "inmem-peer-99"},
        )
        assert fo_inmem.status_code == 200
        assert fo_inmem.json()["failed_node_id"] == "inmem-peer-99"
        assert fo_inmem.json()["protocol"] == MESH_PROTOCOL_NAME

        # Unknown node still returns 404.
        fo_missing = await authed_client.post(
            "/api/mesh/failover",
            json={"failed_node_id": "nonexistent-node-404"},
        )
        assert fo_missing.status_code == 404

        # Advance local fencing_token to 5, then send stale leader heartbeat (fencing_token=1) -> 409 Conflict!
        reg_res = await authed_client.post(
            "/api/mesh/nodes/register",
            json={
                "node_id": "stale-peer-01",
                "hostname": "stale-host",
                "ip_address": "10.99.0.1",
                "port": 8000,
                "capacity": 4,
                "role": "follower",
            },
        )
        assert reg_res.status_code == 201
        orch.fencing_token = 5
        orch.current_term = 5

        stale_hb = {
            "node_id": "stale-peer-01",
            "hostname": "stale-host",
            "ip_address": "10.99.0.1",
            "port": 8000,
            "capacity": 4,
            "role": "leader",
            "term": 1,
            "fencing_token": 1,
        }
        raw_hb = json.dumps(stale_hb).encode("utf-8")
        ts_str = str(int(time.time()))
        sig = compute_mesh_signature(ts_str, raw_hb)
        hb_res = await authed_client.post(
            "/api/mesh/heartbeat",
            content=raw_hb,
            headers={
                "Content-Type": "application/json",
                MESH_TS_HEADER: ts_str,
                MESH_SIG_HEADER: sig,
            },
        )
        assert hb_res.status_code == 409

        # Test /api/mesh/request-vote enforces single-vote-per-term over HTTP.
        vote1 = {"candidate_id": "stale-peer-01", "term": 6, "fencing_token": 5}
        raw_v1 = json.dumps(vote1).encode("utf-8")
        sig_v1 = compute_mesh_signature(ts_str, raw_v1)
        v1_res = await authed_client.post(
            "/api/mesh/request-vote",
            content=raw_v1,
            headers={
                "Content-Type": "application/json",
                MESH_TS_HEADER: ts_str,
                MESH_SIG_HEADER: sig_v1,
            },
        )
        assert v1_res.status_code == 200
        assert v1_res.json()["vote_granted"] is True

        # Second competing candidate in same term=6 is rejected.
        vote2 = {"candidate_id": "competing-node-02", "term": 6, "fencing_token": 5}
        # Register competing-node-02 so route maps to tenant 1 orchestrator.
        await authed_client.post(
            "/api/mesh/nodes/register",
            json={
                "node_id": "competing-node-02",
                "hostname": "competing-host",
                "ip_address": "10.99.0.2",
                "port": 8000,
                "capacity": 4,
                "role": "follower",
            },
        )
        raw_v2 = json.dumps(vote2).encode("utf-8")
        sig_v2 = compute_mesh_signature(ts_str, raw_v2)
        v2_res = await authed_client.post(
            "/api/mesh/request-vote",
            content=raw_v2,
            headers={
                "Content-Type": "application/json",
                MESH_TS_HEADER: ts_str,
                MESH_SIG_HEADER: sig_v2,
            },
        )
        assert v2_res.status_code == 200
        assert v2_res.json()["vote_granted"] is False
        assert v2_res.json()["reason"] == "already_voted_for:stale-peer-01"

        # Verify failed handoff surfaces in /api/mesh/failover and /api/mesh/status.
        cam_res = await authed_client.post(
            "/api/cameras",
            json={
                "name": "Handoff Failure Cam",
                "source_type": "rtsp",
                "source_uri": "rtsp://10.99.0.200:554/live",
            },
        )
        assert cam_res.status_code == 201
        cam_id = cam_res.json()["id"]
        reb_res = await authed_client.post("/api/mesh/leases/rebalance")
        assert reb_res.status_code == 200

        # Find which node owns cam_id and force handoff_rpc to reject.
        leases_res = await authed_client.get("/api/mesh/leases")
        owner_node = next(
            lease["assigned_node_id"] for lease in leases_res.json()["leases"] if lease["camera_id"] == cam_id
        )
        orch.handoff_rpc = lambda _target, _cid, _tok: False
        fo_reject = await authed_client.post(
            "/api/mesh/failover",
            json={"failed_node_id": owner_node},
        )
        assert fo_reject.status_code == 200
        fo_body = fo_reject.json()
        assert fo_body["status"] == HANDOFF_STATUS_FAILED
        assert cam_id in fo_body["failed_handoff_cameras"]
        assert cam_id not in fo_body["evacuated_cameras"]

        status_res = await authed_client.get("/api/mesh/status")
        assert status_res.status_code == 200
        status_body = status_res.json()
        assert status_body["protocol"] == MESH_PROTOCOL_NAME
        assert cam_id in status_body["failed_handoff_cameras"]
    finally:
        reset_tenant_mesh_orchestrator()


@pytest.mark.asyncio
async def test_migration_029_idempotency_and_backfill(tmp_path: Path):
    """Migration 029 adds durable fencing & handoff columns, backfills NULLs, and is strictly idempotent."""
    assert "029" in MIGRATION_VERSIONS

    db_path = tmp_path / "legacy_pre_029.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                """
                CREATE TABLE schema_migrations (
                    version VARCHAR(20) PRIMARY KEY,
                    applied_at DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE mesh_nodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    node_id VARCHAR(64) UNIQUE NOT NULL,
                    hostname VARCHAR(100) NOT NULL,
                    ip_address VARCHAR(45) NOT NULL,
                    port INTEGER NOT NULL DEFAULT 8000,
                    role VARCHAR(20) NOT NULL DEFAULT 'follower',
                    capacity_streams INTEGER NOT NULL DEFAULT 8,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    last_heartbeat_at DATETIME NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE mesh_stream_leases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    camera_id INTEGER NOT NULL,
                    assigned_node_id VARCHAR(64) NOT NULL,
                    primary_node_id VARCHAR(64) NOT NULL,
                    is_failover_active BOOLEAN NOT NULL DEFAULT 0,
                    lease_updated_at DATETIME NOT NULL
                )
                """
            )
            await conn.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:v, '2026-06-01T00:00:00+00:00')"
                ),
                [{"v": v} for v in MIGRATION_VERSIONS if v != "029"],
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO mesh_nodes (
                    tenant_id, node_id, hostname, ip_address, port, role,
                    capacity_streams, is_active, last_heartbeat_at, created_at
                ) VALUES (
                    1, 'legacy-node-1', 'edge-01', '10.0.0.5', 8000, 'follower',
                    8, 1, '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00'
                )
                """
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO mesh_stream_leases (
                    tenant_id, camera_id, assigned_node_id, primary_node_id,
                    is_failover_active, lease_updated_at
                ) VALUES (
                    1, 42, 'legacy-node-1', 'legacy-node-1',
                    0, '2026-06-01T00:00:00+00:00'
                )
                """
            )

        assert await run_migrations(engine) == ["029"]
        # Second run is a no-op (idempotent).
        assert await run_migrations(engine) == []

        # Re-invoking the migration helper directly is also idempotent.
        async with engine.begin() as conn:
            await _migrate_029_mesh_fencing_and_handoff(conn)

        async with engine.connect() as conn:
            node_cols = {
                row[1]
                for row in (await conn.exec_driver_sql("PRAGMA table_info(mesh_nodes)")).fetchall()
            }
            assert {"current_term", "voted_for", "fencing_token"}.issubset(node_cols)

            lease_cols = {
                row[1]
                for row in (
                    await conn.exec_driver_sql("PRAGMA table_info(mesh_stream_leases)")
                ).fetchall()
            }
            assert {
                "fencing_token",
                "handoff_status",
                "handoff_target_node_id",
                "handoff_acked_at",
            }.issubset(lease_cols)

            node_row = (
                await conn.exec_driver_sql(
                    "SELECT current_term, voted_for, fencing_token FROM mesh_nodes WHERE node_id = 'legacy-node-1'"
                )
            ).one()
            assert node_row == (0, None, 0)

            lease_row = (
                await conn.exec_driver_sql(
                    "SELECT fencing_token, handoff_status, handoff_target_node_id, handoff_acked_at "
                    "FROM mesh_stream_leases WHERE camera_id = 42"
                )
            ).one()
            assert lease_row == (0, "active", None, None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_durable_election_state_survives_restart(tmp_path: Path):
    """Durable current_term, voted_for, fencing_token, and membership survive orchestrator restart."""
    db_path = tmp_path / "durable_election.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async for session in get_session(engine):
            session.add(Tenant(id=1, name="Durable Site", slug="durable-site"))
            await session.commit()

            orch1 = MeshClusterOrchestrator(
                node_id="node-a", cluster_members=["node-a", "node-b", "node-c"]
            )
            peer_b = MeshClusterOrchestrator(
                node_id="node-b", cluster_members=["node-a", "node-b", "node-c"]
            )
            orch1.record_heartbeat("node-b", "b", "10.0.0.2", 8000, 8)
            orch1.record_heartbeat("node-c", "c", "10.0.0.3", 8000, 8)
            won, _ = orch1.start_election(
                vote_rpc=lambda pid, cid, term, tok: (
                    peer_b.request_vote(cid, term, tok) if pid == "node-b" else False
                )
            )
            assert won is True
            assert orch1.current_term == 1
            assert orch1.fencing_token == 1
            await orch1.sync_nodes_to_db(session, tenant_id=1)

            # Simulate restart with fresh orchestrator instance.
            orch_restarted = MeshClusterOrchestrator(node_id="node-a")
            await orch_restarted.load_election_state(session, tenant_id=1)
            assert orch_restarted.current_term == 1
            assert orch_restarted.voted_for == "node-a"
            assert orch_restarted.fencing_token == 1
            assert orch_restarted.total_cluster_nodes == 3
            assert orch_restarted.quorum_size == 2
    finally:
        await engine.dispose()


def test_no_false_raft_claims_in_mesh_modules():
    """Verify inaccurate 'Raft' claims are completely removed from mesh orchestrator and API."""
    repo_root = Path(__file__).resolve().parents[1]
    for rel in ("sentinel/mesh/orchestrator.py", "sentinel/api/mesh.py"):
        content = (repo_root / rel).read_text(encoding="utf-8")
        # Allow only the explicit negative disclaimer ("it is NOT Raft") if present; forbid any Raft claim.
        cleaned = re.sub(r"\(it is NOT Raft\)", "", content)
        assert re.search(r"\braft\b", cleaned, flags=re.IGNORECASE) is None, (
            f"Unexpected Raft claim found in {rel}"
        )


@pytest.mark.asyncio
async def test_sentinel_mesh_peers_populates_membership_quorum_and_authenticated_rpc(
    monkeypatch: pytest.MonkeyPatch,
):
    """SENTINEL_MESH_PEERS populates cluster membership, enforces majority quorum, and wires optional HMAC RPCs."""
    import httpx

    reset_tenant_mesh_orchestrator()
    try:
        # 1. Configured peers (without HMAC secret) populate membership and enforce quorum=2 for 3 nodes,
        # while keeping handoff_rpc=None (preserving fail-closed no_handoff_transport_configured).
        monkeypatch.setenv(
            "SENTINEL_MESH_PEERS",
            "node-b=http://127.0.0.1:8102, node-c=http://127.0.0.1:8103",
        )
        monkeypatch.delenv("SENTINEL_MESH_SHARED_SECRET", raising=False)

        ids, urls = parse_mesh_peers_env()
        assert ids == ["node-b", "node-c"]
        assert urls == {
            "node-b": "http://127.0.0.1:8102",
            "node-c": "http://127.0.0.1:8103",
        }

        orch = get_tenant_mesh_orchestrator(7)
        assert {"node-b", "node-c"} <= orch.known_members
        assert orch.peer_urls == urls
        assert orch.total_cluster_nodes == 3
        assert orch.quorum_size == 2
        assert orch.vote_rpc is None
        assert orch.handoff_rpc is None

        # Without peer votes, 1 self-vote < quorum 2 -> election MUST fail!
        won, msg = orch.start_election()
        assert won is False
        assert orch.role != MeshRole.LEADER
        assert "1/2" in msg

        # 2. When SENTINEL_MESH_SHARED_SECRET is ALSO set, authenticated vote_rpc and handoff_rpc are wired.
        secret = "test-cluster-hmac-secret-34"
        monkeypatch.setenv("SENTINEL_MESH_SHARED_SECRET", secret)
        orch_auth = get_tenant_mesh_orchestrator(8)
        assert orch_auth.total_cluster_nodes == 3
        assert orch_auth.quorum_size == 2
        assert orch_auth.vote_rpc is not None
        assert orch_auth.handoff_rpc is not None

        # 3. Verify authenticated HTTP vote_rpc and handoff_rpc send valid HMAC-SHA256 headers and handle responses.
        seen_requests: list[tuple[str, str, str, bytes]] = []

        def _mock_handler(request: httpx.Request) -> httpx.Response:
            ts_hdr = request.headers.get(MESH_TS_HEADER, "")
            sig_hdr = request.headers.get(MESH_SIG_HEADER, "")
            expected_sig = compute_mesh_signature(ts_hdr, request.content, secret=secret.encode("utf-8"))
            assert sig_hdr == expected_sig, "HMAC signature header mismatch"
            seen_requests.append((request.method, str(request.url), ts_hdr, request.content))
            if request.url.path == "/api/mesh/request-vote":
                body = json.loads(request.content.decode("utf-8"))
                granted = str(request.url).startswith("http://127.0.0.1:8102")
                return httpx.Response(
                    200,
                    json={
                        "voter_id": "node-b" if granted else "node-c",
                        "term": body["term"],
                        "vote_granted": granted,
                        "fencing_token": body["fencing_token"],
                        "reason": "vote_granted" if granted else "denied",
                    },
                )
            if request.url.path == "/api/mesh/handoff-ack":
                body = json.loads(request.content.decode("utf-8"))
                return httpx.Response(
                    200,
                    json={
                        "acknowledged": True,
                        "camera_id": body["camera_id"],
                        "fencing_token": body["fencing_token"],
                    },
                )
            return httpx.Response(404)

        mock_transport = httpx.MockTransport(_mock_handler)
        vote_rpc = build_authenticated_mesh_vote_rpc(
            urls, shared_secret=secret, transport=mock_transport
        )
        handoff_rpc = build_authenticated_mesh_handoff_rpc(
            urls,
            shared_secret=secret,
            local_node_id=orch_auth.node_id,
            transport=mock_transport,
        )

        # node-b grants vote + self vote = 2/2 quorum -> elected LEADER!
        won_auth, _ = orch_auth.start_election(vote_rpc=vote_rpc)
        assert won_auth is True
        assert orch_auth.role == MeshRole.LEADER
        assert orch_auth.last_election_votes == 2
        assert orch_auth.fencing_token == 1

        # Authenticated handoff ACK to node-b returns True; unknown peer fails closed (False).
        assert await handoff_rpc("node-b", 42, 2) is True
        assert await handoff_rpc(orch_auth.node_id, 42, 2) is True
        assert await handoff_rpc("unknown-peer", 42, 2) is False
        assert any(url.endswith("/api/mesh/request-vote") for _, url, _, _ in seen_requests)
        assert any(url.endswith("/api/mesh/handoff-ack") for _, url, _, _ in seen_requests)
    finally:
        reset_tenant_mesh_orchestrator()
