"""API integration tests for Decentralized Sentinel Mesh endpoints."""

import json
import time

import pytest

from sentinel.api.mesh import MESH_SIG_HEADER, MESH_TS_HEADER, compute_mesh_signature
from sentinel.mesh.orchestrator import (
    MESH_PROTOCOL_NAME,
    MeshClusterOrchestrator,
    get_tenant_mesh_orchestrator,
    reset_tenant_mesh_orchestrator,
)


@pytest.mark.asyncio
async def test_mesh_api_lifecycle(authed_client):
    reset_tenant_mesh_orchestrator()
    try:
        # 0. Inspect initial status on standalone single-node cluster
        status_res = await authed_client.get("/api/mesh/status")
        assert status_res.status_code == 200
        status_data = status_res.json()
        assert status_data["protocol"] == MESH_PROTOCOL_NAME
        assert status_data["total_cluster_nodes"] == 1
        assert status_data["quorum_size"] == 1
        assert status_data["failed_handoff_cameras"] == []

        # Single-node standalone election succeeds cleanly
        solo_elec = await authed_client.post("/api/mesh/election")
        assert solo_elec.status_code == 200
        solo_body = solo_elec.json()
        assert solo_body["protocol"] == MESH_PROTOCOL_NAME
        assert solo_body["election_successful"] is True
        assert solo_body["fencing_token"] == 1
        assert solo_body["current_term"] == 1

        # 1. Register a peer mesh node (cluster now has 2 nodes, quorum=2)
        reg_res = await authed_client.post(
            "/api/mesh/nodes/register",
            json={
                "node_id": "orin-node-02",
                "hostname": "orin-appliance-02",
                "ip_address": "192.168.1.102",
                "port": 8000,
                "capacity": 8,
                "role": "follower",
            },
        )
        assert reg_res.status_code == 201
        reg_data = reg_res.json()
        assert reg_data["node_id"] == "orin-node-02"
        assert reg_data["protocol"] == MESH_PROTOCOL_NAME
        assert reg_data["total_cluster_nodes"] == 2
        assert reg_data["quorum_size"] == 2

        # 2. Ingest signed cluster heartbeat
        hb_payload = {
            "node_id": "orin-node-02",
            "hostname": "orin-appliance-02",
            "ip_address": "192.168.1.102",
            "port": 8000,
            "capacity": 8,
            "role": "follower",
            "term": 1,
        }
        raw_hb = json.dumps(hb_payload).encode("utf-8")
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
        assert hb_res.status_code == 200
        assert hb_res.json()["status"] == "acknowledged"
        assert hb_res.json()["protocol"] == MESH_PROTOCOL_NAME

        # 3. List mesh nodes (read-only)
        nodes_res = await authed_client.get("/api/mesh/nodes")
        assert nodes_res.status_code == 200
        nodes_data = nodes_res.json()
        assert nodes_data["protocol"] == MESH_PROTOCOL_NAME
        assert nodes_data["total_nodes"] >= 2
        assert nodes_data["quorum_size"] == 2
        assert any(n["node_id"] == "orin-node-02" for n in nodes_data["nodes"])

        # 4a. Without explicit peer RequestVote transport, 2-node election fails quorum (1 < 2)
        elec_no_quorum = await authed_client.post("/api/mesh/election")
        assert elec_no_quorum.status_code == 200
        assert elec_no_quorum.json()["election_successful"] is False
        assert elec_no_quorum.json()["granted_votes"] == 1
        assert elec_no_quorum.json()["quorum_size"] == 2

        # 4b. Wire explicit RequestVote RPC to peer orchestrator -> quorum election succeeds
        orch = get_tenant_mesh_orchestrator(1)
        peer_orch = MeshClusterOrchestrator(
            node_id="orin-node-02",
            cluster_members=[orch.node_id, "orin-node-02"],
        )
        orch.vote_rpc = lambda _pid, cid, term, tok: peer_orch.request_vote(cid, term, tok)

        elec_res = await authed_client.post("/api/mesh/election")
        assert elec_res.status_code == 200
        elec_data = elec_res.json()
        assert elec_data["protocol"] == MESH_PROTOCOL_NAME
        assert elec_data["election_successful"] is True
        assert elec_data["granted_votes"] == 2
        assert elec_data["fencing_token"] >= 2

        # 5. Create camera and rebalance leases
        cam_create = await authed_client.post(
            "/api/cameras",
            json={
                "name": "Perimeter Cam 1",
                "source_type": "rtsp",
                "source_uri": "rtsp://192.168.1.200:554/live",
            },
        )
        assert cam_create.status_code == 201

        reb_res = await authed_client.post("/api/mesh/leases/rebalance")
        assert reb_res.status_code == 200
        assert reb_res.json()["protocol"] == MESH_PROTOCOL_NAME

        # 6. List leases and confirm fencing_token + handoff_status
        leases_res = await authed_client.get("/api/mesh/leases")
        assert leases_res.status_code == 200
        leases = leases_res.json()["leases"]
        assert len(leases) >= 1
        assert leases[0]["handoff_status"] == "active"
        assert leases[0]["fencing_token"] >= 2

        # 7. Failover orin-node-02 -> local node ACKs two-phase handoff
        fo_res = await authed_client.post(
            "/api/mesh/failover",
            json={"failed_node_id": "orin-node-02"},
        )
        assert fo_res.status_code == 200
        fo_data = fo_res.json()
        assert fo_data["protocol"] == MESH_PROTOCOL_NAME
        assert fo_data["failed_node_id"] == "orin-node-02"
        assert fo_data["status"] == "completed"
        assert fo_data["failed_handoff_cameras"] == []
    finally:
        reset_tenant_mesh_orchestrator()
