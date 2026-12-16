"""API integration tests for S3 Archival endpoints."""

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

    # 3. Test connection (signature validation)
    test_res = await authed_client.post("/api/s3-archive/test-connection")
    assert test_res.status_code == 200
    test_data = test_res.json()
    assert test_data["status"] == "valid"
    assert "https://minio.internal:9000" in test_data["presigned_sample_url"]

    # 4. List archived clips
    clips_res = await authed_client.get("/api/s3-archive/clips")
    assert clips_res.status_code == 200
    assert "total_archived_clips" in clips_res.json()

    # 5. Run storage reclamation
    rec_res = await authed_client.post("/api/s3-archive/reclaim", json={"older_than_days": 30})
    # Deleting local footage copies requires owner approval and runs in the worker.
    assert rec_res.status_code == 202
    assert rec_res.json()["change_request"]["action"] == "storage.reclaim_archived"
