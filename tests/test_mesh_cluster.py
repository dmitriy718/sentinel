"""Unit tests for Decentralized Sentinel Mesh cluster orchestrator."""

from sentinel.mesh.orchestrator import MeshClusterOrchestrator, MeshRole


def test_mesh_heartbeat_and_stepdown():
    orch = MeshClusterOrchestrator(node_id="local-node-01")
    assert orch.role == MeshRole.LEADER
    assert orch.current_term == 1

    # Ingest heartbeat from peer claiming higher term leadership
    orch.record_heartbeat(
        node_id="peer-node-02",
        hostname="peer-appliance-02",
        ip_address="192.168.1.50",
        port=8000,
        capacity=12,
        role="leader",
        term=2,
    )

    assert orch.role == MeshRole.FOLLOWER
    assert orch.current_term == 2
    assert orch.leader_id == "peer-node-02"
    assert len(orch.get_healthy_nodes()) == 1


def test_mesh_election():
    orch = MeshClusterOrchestrator(node_id="local-node-01")
    orch.role = MeshRole.FOLLOWER
    orch.current_term = 2

    # Add healthy peer
    orch.record_heartbeat(
        node_id="peer-node-02",
        hostname="peer-appliance-02",
        ip_address="192.168.1.50",
        port=8000,
        capacity=8,
        role="follower",
        term=2,
    )

    won, msg = orch.start_election()
    assert won is True
    assert orch.role == MeshRole.LEADER
    assert orch.current_term == 3
    assert orch.leader_id == "local-node-01"
