"""API integration tests for Multi-Camera Re-Identification endpoints."""

import pytest


@pytest.mark.asyncio
async def test_reid_api_workflow(authed_client):
    # 1. Configure topology edge
    topo_res = await authed_client.post(
        "/api/reid/topology",
        json={
            "from_camera_id": 1,
            "to_camera_id": 2,
            "min_transit_seconds": 1.0,
            "max_transit_seconds": 180.0,
        },
    )
    assert topo_res.status_code == 200
    assert topo_res.json()["status"] == "configured"

    # 2. List topology edges
    list_topo = await authed_client.get("/api/reid/topology")
    assert list_topo.status_code == 200
    assert list_topo.json()["total"] >= 1

    # 3. Ingest detection at Camera 1
    dummy_feat = [0.1] * 512
    ingest_res = await authed_client.post(
        "/api/reid/ingest",
        json={
            "camera_id": 1,
            "label": "person",
            "feature_vector": dummy_feat,
            "metadata": {"bbox": [10, 20, 100, 200], "confidence": 0.92},
        },
    )
    assert ingest_res.status_code == 200
    track_data = ingest_res.json()
    assert track_data["is_new_track"] is True
    global_id = track_data["global_id"]

    # 4. List global tracks
    tracks_res = await authed_client.get("/api/reid/tracks")
    assert tracks_res.status_code == 200
    tracks = tracks_res.json()["tracks"]
    assert any(t["global_id"] == global_id for t in tracks)

    # 5. Get track trajectory detail
    detail_res = await authed_client.get(f"/api/reid/tracks/{global_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["global_id"] == global_id
    assert len(detail["trajectory"]) >= 1

    # 6. Query by feature vector
    match_res = await authed_client.post(
        "/api/reid/match",
        json={
            "feature_vector": dummy_feat,
            "label": "person",
            "top_k": 5,
        },
    )
    assert match_res.status_code == 200
    matches = match_res.json()["matches"]
    assert len(matches) >= 1
    assert matches[0]["global_id"] == global_id
    assert matches[0]["similarity"] > 0.99

    # 7. Get Re-ID statistics
    stats_res = await authed_client.get("/api/reid/stats")
    assert stats_res.status_code == 200
    assert stats_res.json()["active_global_tracks"] >= 1
