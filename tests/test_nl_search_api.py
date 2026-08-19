"""Tests for natural language video search API."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.camera import Camera
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.services.nl_search import embed_text
from sentinel.utils.security import hash_password


@pytest.fixture
async def authed_client_with_embeddings():
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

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

        # Seed indexed frame embeddings
        emb1 = embed_text("person in red jacket")
        if emb1 is not None:
            frame1 = FrameEmbedding(
                tenant_id=tenant.id,
                camera_id=camera.id,
                embedding=emb1.tobytes(),
                thumbnail_path="/tmp/test_person_red.jpg",
                detected_objects=["person"],
            )
            session.add(frame1)

        emb2 = embed_text("white delivery truck")
        if emb2 is not None:
            frame2 = FrameEmbedding(
                tenant_id=tenant.id,
                camera_id=camera.id,
                embedding=emb2.tobytes(),
                thumbnail_path="/tmp/test_truck.jpg",
                detected_objects=["truck"],
            )
            session.add(frame2)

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


@pytest.mark.asyncio
async def test_nl_search_returns_ranked_results(authed_client_with_embeddings):
    """Verify natural language search returns ranked keyframe matches."""
    response = await authed_client_with_embeddings.get("/api/nl-search?q=person+in+red+jacket")
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "person in red jacket"
    assert data["total_frames_searched"] >= 2
    assert len(data["results"]) >= 1
    top = data["results"][0]
    assert top["similarity"] > 0.5
    assert "person" in top["detected_objects"]


@pytest.mark.asyncio
async def test_query_too_short(authed_client):
    response = await authed_client.get("/api/nl-search?q=a")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_query_too_long(authed_client):
    response = await authed_client.get(f"/api/nl-search?q={'a' * 201}")
    assert response.status_code == 422
