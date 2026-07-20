"""Tests for face recognition API endpoints."""

import base64

import pytest
import sentinel.api.faces as faces_api
import sentinel.services.face_recognition as face_service
from sentinel.api.faces import face_recognition_capability
from sentinel.config import SentinelConfig
from sentinel.main import app
from sentinel.models.base import get_session
from sentinel.models.face import FaceRecognitionLog, KnownFace
from tests.conftest import _fake_embedding


@pytest.fixture(autouse=True)
def enable_optional_face_api():
    """Exercise dormant CRUD code without weakening the production gate."""
    app.dependency_overrides[face_recognition_capability] = lambda: None
    yield
    app.dependency_overrides.pop(face_recognition_capability, None)


def _fake_image_b64() -> str:
    return base64.b64encode(b"test-image").decode()


@pytest.fixture(autouse=True)
def provision_fake_face_runtime(monkeypatch, tmp_path):
    """API tests exercise the boundary without loading a heavyweight AI model."""
    config = SentinelConfig(storage={"clips_dir": str(tmp_path)})
    monkeypatch.setattr(faces_api, "load_config", lambda: config)
    monkeypatch.setattr(
        face_service,
        "enroll_face_image",
        lambda image_bytes, config: (_fake_embedding(), b"jpeg-thumbnail"),
    )
    monkeypatch.setattr(
        face_service,
        "model_status",
        lambda config=None: {
            "available": True,
            "enabled": True,
            "model": "insightface/buffalo_s",
            "reason": None,
        },
    )


# --- Known Faces CRUD ---

@pytest.mark.asyncio
async def test_create_known_face(authed_client):
    resp = await authed_client.post("/api/faces/known", json={
        "name": "Alice",
        "label": "employee",
        "image_b64": _fake_image_b64(),
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Alice"
    assert data["label"] == "employee"
    assert data["is_active"] is True


@pytest.mark.asyncio
async def test_create_known_face_invalid_label(authed_client):
    resp = await authed_client.post("/api/faces/known", json={
        "name": "Bad",
        "label": "invalid_label",
        "image_b64": _fake_image_b64(),
    })
    assert resp.status_code == 400
    assert "Label" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_known_face_invalid_base64(authed_client):
    resp = await authed_client.post("/api/faces/known", json={
        "name": "Bad",
        "label": "employee",
        "image_b64": "not-valid-base64!!!",
    })
    assert resp.status_code == 400
    assert "base64" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_list_known_faces_empty(authed_client):
    resp = await authed_client.get("/api/faces/known")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_known_faces_populated(authed_client):
    await authed_client.post("/api/faces/known", json={
        "name": "Alice", "label": "employee", "image_b64": _fake_image_b64(),
    })
    await authed_client.post("/api/faces/known", json={
        "name": "Bob", "label": "vip", "image_b64": _fake_image_b64(),
    })
    resp = await authed_client.get("/api/faces/known")
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_list_known_faces_filter_label(authed_client):
    await authed_client.post("/api/faces/known", json={
        "name": "Alice", "label": "employee", "image_b64": _fake_image_b64(),
    })
    await authed_client.post("/api/faces/known", json={
        "name": "Bob", "label": "banned", "image_b64": _fake_image_b64(),
    })
    resp = await authed_client.get("/api/faces/known?label=banned")
    assert len(resp.json()) == 1
    assert resp.json()[0]["name"] == "Bob"


@pytest.mark.asyncio
async def test_list_known_faces_active_only(authed_client):
    create = await authed_client.post("/api/faces/known", json={
        "name": "Inactive", "label": "employee", "image_b64": _fake_image_b64(),
    })
    fid = create.json()["id"]
    await authed_client.patch(f"/api/faces/known/{fid}", json={"is_active": False})

    resp_active = await authed_client.get("/api/faces/known?active_only=true")
    resp_all = await authed_client.get("/api/faces/known?active_only=false")
    assert len(resp_active.json()) == 0
    assert len(resp_all.json()) == 1


@pytest.mark.asyncio
async def test_get_known_face(authed_client):
    create = await authed_client.post("/api/faces/known", json={
        "name": "Charlie", "label": "visitor", "image_b64": _fake_image_b64(),
    })
    fid = create.json()["id"]
    resp = await authed_client.get(f"/api/faces/known/{fid}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Charlie"


@pytest.mark.asyncio
async def test_get_known_face_not_found(authed_client):
    resp = await authed_client.get("/api/faces/known/999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_known_face(authed_client):
    create = await authed_client.post("/api/faces/known", json={
        "name": "Dave", "label": "employee", "image_b64": _fake_image_b64(),
    })
    fid = create.json()["id"]
    resp = await authed_client.patch(f"/api/faces/known/{fid}", json={
        "name": "David", "alert_on_sight": True,
    })
    assert resp.status_code == 200
    assert resp.json()["name"] == "David"
    assert resp.json()["alert_on_sight"] is True


@pytest.mark.asyncio
async def test_delete_known_face(authed_client):
    create = await authed_client.post("/api/faces/known", json={
        "name": "Delete Me", "label": "employee", "image_b64": _fake_image_b64(),
    })
    fid = create.json()["id"]
    resp = await authed_client.delete(f"/api/faces/known/{fid}")
    assert resp.status_code == 204
    get_resp = await authed_client.get(f"/api/faces/known/{fid}")
    assert get_resp.status_code == 404


# --- Recognition Log ---

@pytest.mark.asyncio
async def test_log_empty(authed_client):
    resp = await authed_client.get("/api/faces/log")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_log_with_data(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(FaceRecognitionLog(
            tenant_id=tenant.id, camera_id=camera.id,
            confidence=0.85, is_recognized=True,
            matched_name="Alice", matched_label="employee",
        ))
        session.add(FaceRecognitionLog(
            tenant_id=tenant.id, camera_id=camera.id,
            confidence=0.3, is_recognized=False,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/faces/log")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_log_filter_recognized_only(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(FaceRecognitionLog(
            tenant_id=tenant.id, camera_id=camera.id,
            confidence=0.85, is_recognized=True,
            matched_name="Alice",
        ))
        session.add(FaceRecognitionLog(
            tenant_id=tenant.id, camera_id=camera.id,
            confidence=0.3, is_recognized=False,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/faces/log?recognized_only=true")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert len(resp.json()) == 1
    assert resp.json()[0]["is_recognized"] is True


# --- Stats ---

@pytest.mark.asyncio
async def test_stats_empty(authed_client):
    resp = await authed_client.get("/api/faces/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_known_faces"] == 0
    assert data["detections_today"] == 0


@pytest.mark.asyncio
async def test_stats_populated(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(KnownFace(
            tenant_id=tenant.id, name="Alice", label="employee",
            embedding=_fake_embedding(),
        ))
        session.add(KnownFace(
            tenant_id=tenant.id, name="Bad Guy", label="banned",
            embedding=_fake_embedding(),
        ))
        session.add(FaceRecognitionLog(
            tenant_id=tenant.id, camera_id=camera.id,
            confidence=0.9, is_recognized=True,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/faces/stats")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    data = resp.json()
    assert data["total_known_faces"] == 2
    assert data["active_faces"] == 2
    assert data["banned_faces"] == 1
    assert data["detections_today"] == 1
    assert data["recognized_today"] == 1


# --- Status ---

@pytest.mark.asyncio
async def test_face_status(authed_client):
    resp = await authed_client.get("/api/faces/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "available" in data
    assert data["model"] == "insightface/buffalo_s"
    assert data["embedding_dim"] == 512
    assert data["match_threshold"] == 0.6
