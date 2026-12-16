"""Tests for Active Learning feedback loop and dataset export."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.utils.security import hash_password
from sentinel.services.active_learning import ActiveLearningManager, FeedbackSubmission


@pytest.fixture
async def authed_client_with_alert(tmp_path):
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_thumb = tmp_path / "thumb.jpg"
    fake_thumb.write_bytes(b"fake_jpeg_content")

    async for session in get_session(engine):
        tenant = Tenant(name="Test", slug="test")
        session.add(tenant)
        await session.flush()
        user = User(
            tenant_id=tenant.id,
            email="test@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(user)
        camera = Camera(
            tenant_id=tenant.id, name="Cam1", source_type="usb", source_uri="/dev/video0"
        )
        session.add(camera)
        await session.flush()
        alert = Alert(
            tenant_id=tenant.id,
            camera_id=camera.id,
            alert_type="intrusion",
            severity="high",
            confidence=0.9,
            bbox={"x1": 10, "y1": 10, "x2": 100, "y2": 100},
        )
        session.add(alert)
        await session.flush()
        clip = AlertClip(
            alert_id=alert.id,
            file_path=str(tmp_path / "test.mp4"),
            duration_s=30.0,
            thumbnail_path=str(fake_thumb),
            size_bytes=1000,
        )
        session.add(clip)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    login = await client.post(
        "/api/auth/login",
        json={"email": "test@test.com", "password": "password123"},
    )
    token = login.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    yield client
    await client.aclose()
    app.dependency_overrides.pop(get_db_session, None)


def test_active_learning_manager_record_feedback(tmp_path):
    """Verify false positive feedback creates structured active learning record."""
    manager = ActiveLearningManager(tmp_path)
    
    # Create fake frame inside tenant's confined clips directory
    fake_frame = tmp_path / "clips" / "1" / "test_thumb.jpg"
    fake_frame.parent.mkdir(parents=True, exist_ok=True)
    fake_frame.write_bytes(b"dummy_jpeg_bytes")

    submission = FeedbackSubmission(
        alert_id=42,
        camera_id=1,
        is_false_positive=True,
        reason="shadow_or_reflection",
        notes="Tree shadow on wall",
        corrected_class="shadow",
    )

    saved_dir = manager.record_feedback(
        submission=submission,
        thumbnail_path=str(fake_frame),
        original_bbox={"x1": 10, "y1": 20, "x2": 100, "y2": 200},
        original_class="person",
        confidence=0.85,
        tenant_id=1,
    )

    assert saved_dir is not None
    assert (Path(saved_dir) / "frame.jpg").is_file()
    assert (Path(saved_dir) / "metadata.json").is_file()
    assert (Path(saved_dir) / "active_learning.json").is_file()

    stats = manager.get_dataset_stats(1)
    assert stats["total_samples"] == 1
    assert stats["reasons"].get("shadow_or_reflection") == 1
    assert stats["readiness_score"] > 0


def test_active_learning_export_yolo_zip(tmp_path):
    """Verify exporting dataset generates valid YOLO-formatted ZIP archive."""
    manager = ActiveLearningManager(tmp_path)
    fake_frame = tmp_path / "clips" / "1" / "test_thumb.jpg"
    fake_frame.parent.mkdir(parents=True, exist_ok=True)
    fake_frame.write_bytes(b"dummy_jpeg_bytes")

    submission = FeedbackSubmission(
        alert_id=101,
        camera_id=2,
        is_false_positive=True,
        reason="wrong_classification",
    )
    manager.record_feedback(
        submission=submission,
        thumbnail_path=str(fake_frame),
        original_bbox={"x1": 50, "y1": 50, "x2": 200, "y2": 200},
        original_class="car",
        confidence=0.9,
        tenant_id=1,
    )

    zip_path = tmp_path / "export.zip"
    exported = manager.export_yolo_zip(1, zip_path)
    assert exported.is_file()
    assert exported.stat().st_size > 0


@pytest.mark.asyncio
async def test_alert_feedback_endpoint(authed_client_with_alert):
    """Verify POST /api/alerts/{id}/feedback updates alert and saves record."""
    resp = await authed_client_with_alert.post(
        "/api/alerts/1/feedback",
        json={
            "is_false_positive": True,
            "reason": "shadow_or_reflection",
            "notes": "Automated test false positive",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == 1
    assert data["status"] == "false_positive"
    assert data["recorded"] is True


@pytest.mark.asyncio
async def test_active_learning_analytics_endpoints(authed_client_with_alert):
    """Verify stats and export endpoints return valid dataset telemetry."""
    # 1. Fetch stats
    stats_resp = await authed_client_with_alert.get("/api/analytics/active-learning/stats")
    assert stats_resp.status_code == 200
    data = stats_resp.json()
    assert "total_samples" in data
    assert "readiness_score" in data

    # 2. Export dataset ZIP
    export_resp = await authed_client_with_alert.post("/api/analytics/active-learning/export")
    assert export_resp.status_code == 200
    assert export_resp.headers["Content-Type"] == "application/zip"
