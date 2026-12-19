"""Unit tests for Decentralized Sentinel Mesh cluster orchestrator (Quorum-Fenced Leader Lease)."""

from sentinel.mesh.orchestrator import (
    MESH_PROTOCOL_NAME,
    MeshClusterOrchestrator,
    MeshRole,
)


def test_mesh_defaults_to_follower_and_single_node_elects_cleanly():
    orch = MeshClusterOrchestrator(node_id="local-node-01")
    assert orch.protocol == MESH_PROTOCOL_NAME
    assert orch.role == MeshRole.FOLLOWER
    assert orch.current_term == 0
    assert orch.fencing_token == 0
    assert orch.total_cluster_nodes == 1
    assert orch.quorum_size == 1

    won, msg = orch.start_election()
    assert won is True
    assert orch.role == MeshRole.LEADER
    assert orch.current_term == 1
    assert orch.fencing_token == 1
    assert orch.leader_id == "local-node-01"
    assert "LEADER" in msg


def test_mesh_heartbeat_and_stepdown():
    orch = MeshClusterOrchestrator(node_id="local-node-01")
    won, _ = orch.start_election()
    assert won is True
    assert orch.role == MeshRole.LEADER
    assert orch.current_term == 1
    assert orch.fencing_token == 1

    # Ingest heartbeat from peer claiming higher term and fencing token leadership
    orch.record_heartbeat(
        node_id="peer-node-02",
        hostname="peer-appliance-02",
        ip_address="192.168.1.50",
        port=8000,
        capacity=12,
        role="leader",
        term=2,
        fencing_token=2,
    )

    assert orch.role == MeshRole.FOLLOWER
    assert orch.current_term == 2
    assert orch.fencing_token == 2
    assert orch.leader_id == "peer-node-02"
    assert orch.total_cluster_nodes == 2
    assert orch.quorum_size == 2
    assert len(orch.get_healthy_nodes()) == 1


def test_mesh_election_requires_explicit_peer_vote_grants():
    peer = MeshClusterOrchestrator(
        node_id="peer-node-02",
        cluster_members=["local-node-01", "peer-node-02"],
    )
    orch = MeshClusterOrchestrator(
        node_id="local-node-01",
        cluster_members=["local-node-01", "peer-node-02"],
    )
    orch.current_term = 2
    peer.current_term = 2

    # Record healthy peer heartbeat, but WITHOUT an explicit vote_rpc transport.
    orch.record_heartbeat(
        node_id="peer-node-02",
        hostname="peer-appliance-02",
        ip_address="192.168.1.50",
        port=8000,
        capacity=8,
        role="follower",
        term=2,
    )

    # Healthy heartbeats alone do NOT count as election votes.
    won_without_rpc, _ = orch.start_election()
    assert won_without_rpc is False
    assert orch.role == MeshRole.FOLLOWER
    assert orch.leader_id is None
    assert orch.current_term == 3

    # With explicit RequestVote RPC to peer, quorum (2/2) is won and fencing token increments.
    def vote_rpc(peer_id: str, candidate_id: str, term: int, token: int):
        assert peer_id == "peer-node-02"
        return peer.request_vote(candidate_id, term, token)

    won, msg = orch.start_election(vote_rpc=vote_rpc)
    assert won is True
    assert orch.role == MeshRole.LEADER
    assert orch.current_term == 4
    assert orch.fencing_token == 1
    assert orch.leader_id == "local-node-01"
    assert peer.voted_for == "local-node-01"
    assert "fencing_token=1" in msg
