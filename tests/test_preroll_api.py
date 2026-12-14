"""API integration tests for Pre-Roll RAM Circular Buffer endpoints."""

import base64

import pytest

from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.storage.circular_buffer import global_preroll_manager
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


async def _seed_other_tenant(engine) -> int:
    """Seed a second tenant with its own owner and camera. Returns its camera ID."""
    async for session in get_session(engine):
        tenant = Tenant(name="Other", slug="other")
        session.add(tenant)
        await session.flush()
        session.add(
            User(
                tenant_id=tenant.id,
                email="other@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
        )
        camera = Camera(
            tenant_id=tenant.id,
            name="OtherCam",
            source_type="usb",
            source_uri="/dev/video1",
        )
        session.add(camera)
        await session.commit()
        return camera.id


@pytest.fixture
async def two_tenants():
    """Two isolated tenants. Yields (client_a, cam_a, client_b, cam_b)."""
    engine = await _setup_db()
    _, _, camera_a = await _seed_base(engine)
    cam_b = await _seed_other_tenant(engine)

    client_a = await _make_client(engine, email="test@test.com")
    client_b = await _make_client(engine, email="other@test.com")

    # The manager is a process-wide singleton; start from known-empty buffers.
    global_preroll_manager.get_or_create_buffer(camera_a.id).clear()
    global_preroll_manager.get_or_create_buffer(cam_b).clear()

    yield client_a, camera_a.id, client_b, cam_b

    await client_a.aclose()
    await client_b.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_preroll_api_lifecycle(authed_client):
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Preroll Cam",
            "source_type": "rtsp",
            "source_uri": "rtsp://mock.preroll.local/live",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 1. Clear buffer
    clear_res = await authed_client.post(f"/api/preroll/cameras/{cam_id}/clear")
    assert clear_res.status_code == 200
    assert clear_res.json()["cleared"] is True

    # 2. Push 5 frames
    for i in range(5):
        push_res = await authed_client.post(
            f"/api/preroll/cameras/{cam_id}/push",
            json={
                "data_base64": _b64(f"JPEG_PIXEL_DATA_{i}".encode()),
                "is_keyframe": (i == 0),
                "metadata": {"frame_num": i},
            },
        )
        assert push_res.status_code == 200
        assert push_res.json()["camera_id"] == cam_id

    # 3. Extract pre-roll frames
    extract_res = await authed_client.get(
        f"/api/preroll/cameras/{cam_id}/extract?duration_seconds=5.0"
    )
    assert extract_res.status_code == 200
    extract_data = extract_res.json()
    assert extract_data["frames_extracted"] >= 5
    assert len(extract_data["frames"]) >= 5

    first_frame = extract_data["frames"][0]
    assert first_frame["is_keyframe"] is True
    assert "data_base64" in first_frame

    # 4. Check telemetry
    telem_res = await authed_client.get("/api/preroll/telemetry")
    assert telem_res.status_code == 200
    telem_data = telem_res.json()
    assert telem_data["active_camera_buffers"] >= 1
    assert telem_data["total_frames_in_ram"] >= 5
    assert cam_id in {c["camera_id"] for c in telem_data["cameras"]}


@pytest.mark.asyncio
async def test_preroll_unknown_camera_returns_404(authed_client):
    missing = 999_999
    assert (await authed_client.get(f"/api/preroll/cameras/{missing}/extract")).status_code == 404
    assert (await authed_client.post(f"/api/preroll/cameras/{missing}/clear")).status_code == 404
    push = await authed_client.post(
        f"/api/preroll/cameras/{missing}/push", json={"data_base64": _b64(b"x")}
    )
    assert push.status_code == 404


@pytest.mark.asyncio
async def test_preroll_cross_tenant_extract_denied(two_tenants):
    client_a, cam_a, client_b, _ = two_tenants
    secret = b"TENANT_A_PRIVATE_FRAME"
    res = await client_a.post(
        f"/api/preroll/cameras/{cam_a}/push", json={"data_base64": _b64(secret)}
    )
    assert res.status_code == 200

    res = await client_b.get(f"/api/preroll/cameras/{cam_a}/extract")
    assert res.status_code == 404
    assert _b64(secret) not in res.text


@pytest.mark.asyncio
async def test_preroll_cross_tenant_push_denied(two_tenants):
    client_a, cam_a, client_b, _ = two_tenants
    res = await client_b.post(
        f"/api/preroll/cameras/{cam_a}/push", json={"data_base64": _b64(b"INJECTED")}
    )
    assert res.status_code == 404

    extract = await client_a.get(f"/api/preroll/cameras/{cam_a}/extract")
    assert extract.status_code == 200
    assert extract.json()["frames_extracted"] == 0


@pytest.mark.asyncio
async def test_preroll_cross_tenant_clear_denied(two_tenants):
    client_a, cam_a, client_b, _ = two_tenants
    await client_a.post(f"/api/preroll/cameras/{cam_a}/push", json={"data_base64": _b64(b"KEEP")})

    res = await client_b.post(f"/api/preroll/cameras/{cam_a}/clear")
    assert res.status_code == 404

    extract = await client_a.get(f"/api/preroll/cameras/{cam_a}/extract")
    assert extract.json()["frames_extracted"] == 1


@pytest.mark.asyncio
async def test_preroll_telemetry_scoped_to_tenant(two_tenants):
    client_a, cam_a, client_b, cam_b = two_tenants
    await client_a.post(f"/api/preroll/cameras/{cam_a}/push", json={"data_base64": _b64(b"A1")})
    await client_a.post(f"/api/preroll/cameras/{cam_a}/push", json={"data_base64": _b64(b"A2")})
    await client_b.post(f"/api/preroll/cameras/{cam_b}/push", json={"data_base64": _b64(b"B1")})

    telem_b = (await client_b.get("/api/preroll/telemetry")).json()
    assert {c["camera_id"] for c in telem_b["cameras"]} == {cam_b}
    assert telem_b["active_camera_buffers"] == 1
    assert telem_b["total_frames_in_ram"] == 1

    telem_a = (await client_a.get("/api/preroll/telemetry")).json()
    assert {c["camera_id"] for c in telem_a["cameras"]} == {cam_a}
    assert telem_a["total_frames_in_ram"] == 2
