"""API integration tests for Client SDK endpoints."""

import pytest


@pytest.mark.asyncio
async def test_sdk_api_endpoints(authed_client):
    # 1. Get SDK stats
    stats_res = await authed_client.get("/api/sdk/stats")
    assert stats_res.status_code == 200
    stats_data = stats_res.json()
    assert "python" in stats_data["supported_languages"]
    assert "typescript" in stats_data["supported_languages"]
    assert "go" in stats_data["supported_languages"]

    # 2. Preview manifest for each language
    for lang in ["python", "typescript", "go"]:
        man_res = await authed_client.get(f"/api/sdk/manifest/{lang}")
        assert man_res.status_code == 200
        assert man_res.json()["total_files"] >= 3

    # 3. Download zip bundle for Python
    dl_res = await authed_client.get("/api/sdk/bundle/python")
    assert dl_res.status_code == 200
    assert dl_res.headers["content-type"] == "application/zip"
    assert len(dl_res.content) > 500
