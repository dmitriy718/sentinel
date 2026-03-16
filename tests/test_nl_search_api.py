"""Tests for natural language search API endpoints."""

from datetime import datetime, timezone
from unittest.mock import patch

import numpy as np
import pytest

from sentinel.models.base import get_session
from sentinel.models.frame_embedding import FrameEmbedding


@pytest.mark.asyncio
async def test_clip_unavailable(authed_client):
    with patch("sentinel.api.nl_search.embed_text", return_value=None):
        resp = await authed_client.get("/api/nl-search?q=person+walking")
    assert resp.status_code == 200
    data = resp.json()
    assert data["clip_available"] is False
    assert data["results"] == []


@pytest.mark.asyncio
async def test_no_frames(authed_client):
    fake_emb = np.ones(512, dtype=np.float32)
    with patch("sentinel.api.nl_search.embed_text", return_value=fake_emb):
        resp = await authed_client.get("/api/nl-search?q=person+walking")
    assert resp.status_code == 200
    data = resp.json()
    assert data["clip_available"] is True
    assert data["results"] == []
    assert data["total_frames_searched"] == 0


@pytest.mark.asyncio
async def test_with_results(db_engine):
    engine, tenant, camera = db_engine
    emb_vec = np.random.randn(512).astype(np.float32)

    async for session in get_session(engine):
        session.add(FrameEmbedding(
            tenant_id=tenant.id, camera_id=camera.id,
            embedding=emb_vec.tobytes(),
            thumbnail_path="/tmp/frame1.jpg",
            detected_objects=["person"],
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    with patch("sentinel.api.nl_search.embed_text", return_value=emb_vec):
        resp = await client.get("/api/nl-search?q=person+walking")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert resp.status_code == 200
    data = resp.json()
    assert data["total_frames_searched"] == 1
    assert len(data["results"]) == 1
    assert data["results"][0]["similarity"] > 0


@pytest.mark.asyncio
async def test_filter_by_camera(db_engine):
    engine, tenant, camera = db_engine
    emb_vec = np.random.randn(512).astype(np.float32)

    async for session in get_session(engine):
        session.add(FrameEmbedding(
            tenant_id=tenant.id, camera_id=camera.id,
            embedding=emb_vec.tobytes(),
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    with patch("sentinel.api.nl_search.embed_text", return_value=emb_vec):
        resp = await client.get(f"/api/nl-search?q=test+query&camera_id=999")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert resp.json()["total_frames_searched"] == 0


@pytest.mark.asyncio
async def test_query_too_short(authed_client):
    resp = await authed_client.get("/api/nl-search?q=ab")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_query_too_long(authed_client):
    long_q = "a" * 201
    resp = await authed_client.get(f"/api/nl-search?q={long_q}")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_top_k_respected(db_engine):
    engine, tenant, camera = db_engine
    emb_vec = np.random.randn(512).astype(np.float32)

    async for session in get_session(engine):
        for i in range(10):
            session.add(FrameEmbedding(
                tenant_id=tenant.id, camera_id=camera.id,
                embedding=np.random.randn(512).astype(np.float32).tobytes(),
            ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    with patch("sentinel.api.nl_search.embed_text", return_value=emb_vec):
        resp = await client.get("/api/nl-search?q=test+query&top_k=3")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert len(resp.json()["results"]) <= 3
