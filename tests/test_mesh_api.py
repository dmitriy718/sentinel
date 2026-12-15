"""API integration tests for Decentralized Sentinel Mesh endpoints."""

import json
import time

import pytest

from sentinel.api.mesh import MESH_SIG_HEADER, MESH_TS_HEADER, compute_mesh_signature


@pytest.mark.asyncio
async def test_mesh_api_lifecycle(authed_client):
    # 1. Register a peer mesh node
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
    assert reg_res.json()["node_id"] == "orin-node-02"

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

    # 3. List mesh nodes (read-only)
    nodes_res = await authed_client.get("/api/mesh/nodes")
    assert nodes_res.status_code == 200
    nodes_data = nodes_res.json()
    assert nodes_data["total_nodes"] >= 2
    assert any(n["node_id"] == "orin-node-02" for n in nodes_data["nodes"])

    # 4. Trigger leader election
    elec_res = await authed_client.post("/api/mesh/election")
    assert elec_res.status_code == 200
    assert elec_res.json()["election_successful"] is True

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

    # 6. List leases
    leases_res = await authed_client.get("/api/mesh/leases")
    assert leases_res.status_code == 200
    assert len(leases_res.json()["leases"]) >= 1

    # 7. Failover node
    fo_res = await authed_client.post(
        "/api/mesh/failover",
        json={"failed_node_id": "orin-node-02"},
    )
    assert fo_res.status_code == 200
    assert fo_res.json()["failed_node_id"] == "orin-node-02"
