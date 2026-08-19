"""API integration tests for Visual Rule Graph endpoints."""

import pytest


@pytest.mark.asyncio
async def test_rule_graphs_crud_and_evaluate(authed_client):
    rule_ast = {
        "type": "AND",
        "children": [
            {"type": "zone_presence", "zone": "Zone A", "class_name": "person"},
            {"type": "loiter", "zone": "Zone A", "class_name": "person", "min_seconds": 30.0},
            {"type": "zone_absence", "zone": "Zone B", "class_name": "vehicle"},
        ],
    }

    # 1. Create rule graph
    create_res = await authed_client.post(
        "/api/rules/graphs",
        json={
            "camera_id": 1,
            "name": "Perimeter Loitering Rule",
            "description": "IF in Zone A AND loiters >30s AND no vehicle in Zone B",
            "graph_ast": rule_ast,
            "is_enabled": True,
            "cooldown_seconds": 45,
            "severity": "critical",
            "actions": ["create_alert", "send_push"],
        },
    )
    assert create_res.status_code == 201
    graph_id = create_res.json()["id"]

    # 2. List rule graphs
    list_res = await authed_client.get("/api/rules/graphs")
    assert list_res.status_code == 200
    graphs = list_res.json()["graphs"]
    assert any(g["id"] == graph_id for g in graphs)

    # 3. Get rule graph by ID
    get_res = await authed_client.get(f"/api/rules/graphs/{graph_id}")
    assert get_res.status_code == 200
    assert get_res.json()["name"] == "Perimeter Loitering Rule"

    # 4. Update rule graph
    upd_res = await authed_client.put(
        f"/api/rules/graphs/{graph_id}",
        json={"name": "Updated Perimeter Loitering Rule", "cooldown_seconds": 60},
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["name"] == "Updated Perimeter Loitering Rule"

    # 5. Dry-run evaluate rule AST
    eval_res = await authed_client.post(
        "/api/rules/evaluate",
        json={
            "graph_ast": rule_ast,
            "camera_id": 1,
            "tracks": [
                {
                    "track_id": 11,
                    "class_name": "person",
                    "bbox": [10, 10, 80, 150],
                    "dwell_time_seconds": 45.0,
                    "current_zones": ["Zone A"],
                }
            ],
        },
    )
    assert eval_res.status_code == 200
    eval_data = eval_res.json()
    assert eval_data["triggered"] is True
    assert 11 in eval_data["matching_track_ids"]

    # 6. Delete rule graph
    del_res = await authed_client.delete(f"/api/rules/graphs/{graph_id}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True
