"""API integration tests for S3 Archival endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest


@pytest.mark.asyncio
async def test_s3_archive_api_lifecycle(authed_client):
    # 1. Get initial S3 config
    cfg_res = await authed_client.get("/api/s3-archive/config")
    assert cfg_res.status_code == 200
    assert cfg_res.json()["bucket_name"] == "sentinel-archive"

    # 2a. Sub-floor retention_local_days (< 7) is rejected with 422
    bad_upd = await authed_client.put(
        "/api/s3-archive/config",
        json={
            "endpoint_url": "https://minio.internal:9000",
            "bucket_name": "sentinel-hot-tier",
            "region_name": "us-west-2",
            "access_key_id": "MINIO_ACCESS_KEY_123",
            "secret_access_key": "MINIO_SECRET_KEY_456",
            "storage_class": "STANDARD",
            "retention_local_days": 5,
            "retention_cloud_days": 180,
            "auto_offload_enabled": True,
            "delete_local_after_upload": False,
        },
    )
    assert bad_upd.status_code == 422

    # 2b. Update S3 config at valid retention floor (>= 7)
    upd_res = await authed_client.put(
        "/api/s3-archive/config",
        json={
            "endpoint_url": "https://minio.internal:9000",
            "bucket_name": "sentinel-hot-tier",
            "region_name": "us-west-2",
            "access_key_id": "MINIO_ACCESS_KEY_123",
            "secret_access_key": "MINIO_SECRET_KEY_456",
            "storage_class": "STANDARD",
            "retention_local_days": 7,
            "retention_cloud_days": 180,
            "auto_offload_enabled": True,
            "delete_local_after_upload": False,
        },
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["bucket_name"] == "sentinel-hot-tier"
    assert upd_res.json()["retention_local_days"] == 7

    # 3. Test connection (default probe=False: local signing only, honestly reported)
    test_res = await authed_client.post("/api/s3-archive/test-connection")
    assert test_res.status_code == 200
    test_data = test_res.json()
    assert test_data["status"] == "signed_only_not_probed"
    assert test_data["verified"] is False
    assert "https://minio.internal:9000" in test_data["presigned_sample_url"]

    # 3b. Test connection with live HEAD probe mocked (bucket reachable -> 404)
    mock_resp = MagicMock(status_code=404)
    mock_client = AsyncMock()
    mock_client.head.return_value = mock_resp
    mock_cm = MagicMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_client)
    mock_cm.__aexit__ = AsyncMock(return_value=None)
    with patch("sentinel.api.s3_archive.httpx.AsyncClient", return_value=mock_cm) as cls_mock:
        probe_res = await authed_client.post("/api/s3-archive/test-connection?probe=true")
    assert probe_res.status_code == 200
    probe_data = probe_res.json()
    assert probe_data["status"] == "completed"
    assert probe_data["verified"] is True
    assert probe_data["details"]["http_status"] == 404
    from sentinel.utils.network import PinnedPublicAsyncTransport

    cls_mock.assert_called_once()
    call_kwargs = cls_mock.call_args.kwargs
    assert isinstance(call_kwargs["transport"], PinnedPublicAsyncTransport)
    assert call_kwargs["follow_redirects"] is False
    assert call_kwargs["trust_env"] is False
    assert call_kwargs["timeout"] == 5.0
    mock_client.head.assert_awaited_once()

    # 3c. Test connection with network error -> honest failed status
    failing_client = AsyncMock()
    failing_client.head.side_effect = httpx.ConnectError("connection refused")
    failing_cm = MagicMock()
    failing_cm.__aenter__ = AsyncMock(return_value=failing_client)
    failing_cm.__aexit__ = AsyncMock(return_value=None)
    with patch("sentinel.api.s3_archive.httpx.AsyncClient", return_value=failing_cm):
        fail_res = await authed_client.post(
            "/api/s3-archive/test-connection", json={"probe": True}
        )
    assert fail_res.status_code == 200
    fail_data = fail_res.json()
    assert fail_data["status"] == "failed"
    assert fail_data["verified"] is False
    assert fail_data["details"]["error_type"] == "ConnectError"

    # 4. List archived clips
    clips_res = await authed_client.get("/api/s3-archive/clips")
    assert clips_res.status_code == 200
    assert "total_archived_clips" in clips_res.json()

    # 5. Run storage reclamation
    rec_res = await authed_client.post("/api/s3-archive/reclaim", json={"older_than_days": 30})
    # Deleting local footage copies requires owner approval and runs in the worker.
    assert rec_res.status_code == 202
    assert rec_res.json()["change_request"]["action"] == "storage.reclaim_archived"
