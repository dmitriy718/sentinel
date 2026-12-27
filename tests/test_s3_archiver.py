"""Unit tests for S3 / MinIO Tiered Archival storage engine."""

import datetime

import pytest

from sentinel.storage.s3_archiver import S3ArchivalEngine, S3SigV4Signer


def test_s3_sigv4_presigned_url_generation():
    signer = S3SigV4Signer(
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
    )

    fixed_time = datetime.datetime(2026, 8, 18, 12, 0, 0, tzinfo=datetime.timezone.utc)
    url = signer.generate_presigned_url(
        endpoint_url="https://s3.amazonaws.com",
        bucket="test-sentinel-bucket",
        key="clips/camera_1/alert_123.mp4",
        expires_seconds=3600,
        now=fixed_time,
    )

    assert "https://s3.amazonaws.com/test-sentinel-bucket/clips/camera_1/alert_123.mp4" in url
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20260818%2Fus-east-1%2Fs3%2Faws4_request" in url
    assert "X-Amz-Signature=" in url


@pytest.mark.asyncio
async def test_s3_archiver_record_and_reclaim(tmp_path):
    from sentinel.models.base import get_session
    from tests.conftest import _seed_base, _setup_db

    db_engine = await _setup_db()
    tenant, _, _ = await _seed_base(db_engine)
    engine = S3ArchivalEngine()

    async for session in get_session(db_engine):
        # Create dummy local clip
        clips_dir = tmp_path / "clips"
        (clips_dir / str(tenant.id)).mkdir(parents=True)
        clip_file = clips_dir / str(tenant.id) / "alert_test_001.mp4"
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(b"NOT_TENANT_FOOTAGE")
        clip_file.write_bytes(b"TEST_VIDEO_PAYLOAD_DATA" * 50)

        # Record clip
        meta = await engine.record_archived_clip(
            db=session,
            tenant_id=tenant.id,
            clip_path=clip_file,
        )

        assert meta.id is not None
        assert meta.clip_filename == "alert_test_001.mp4"
        assert meta.is_local_available is True
        assert meta.file_size_bytes == len(b"TEST_VIDEO_PAYLOAD_DATA" * 50)

        # Set uploaded_at to 10 days ago to trigger reclaim
        meta.uploaded_at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
        await session.commit()

        rogue = await engine.record_archived_clip(db=session, tenant_id=tenant.id, clip_path=outside)
        rogue.uploaded_at = meta.uploaded_at
        await session.commit()

        deferred = await engine.reclaim_local_storage(
            session, tenant_id=tenant.id, older_than_days=7, clips_dir=str(clips_dir)
        )
        assert isinstance(deferred, dict)
        assert deferred["media_cleanup_deferred"] is True
        assert clip_file.exists()

        reclaimed = await engine.reclaim_local_storage(
            session,
            tenant_id=tenant.id,
            older_than_days=7,
            clips_dir=str(clips_dir),
            process_outbox=True,
        )
        await session.commit()
        assert "alert_test_001.mp4" in reclaimed
        assert not clip_file.exists()
        # Paths outside the tenant's clip storage are never deleted.
        assert "outside.mp4" not in reclaimed
        assert outside.exists()

    await db_engine.dispose()
