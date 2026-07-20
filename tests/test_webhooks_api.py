"""Tests for webhook CRUD API endpoints."""

import hashlib
import hmac
from unittest.mock import AsyncMock, patch

import pytest

from sentinel.api.webhooks import sign_payload


@pytest.mark.asyncio
async def test_create_webhook(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["url"] == "https://example.com/hook"
    assert data["events"] == ["alert.created"]
    assert data["active"] is True
    assert data["failure_count"] == 0


@pytest.mark.asyncio
async def test_create_webhook_with_secret(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
        "secret": "my-custom-secret",
    })
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_create_webhook_invalid_event(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["invalid.event"],
    })
    assert resp.status_code == 400
    assert "Invalid events" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_webhook_empty_events(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": [],
    })
    assert resp.status_code == 400
    assert "At least one event" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_webhook_invalid_url(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "ftp://example.com/hook",
        "events": ["alert.created"],
    })
    assert resp.status_code == 400
    assert "URL scheme" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_list_webhooks_empty(authed_client):
    resp = await authed_client.get("/api/webhooks")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_webhooks(authed_client):
    await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook1",
        "events": ["alert.created"],
    })
    await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook2",
        "events": ["incident.created"],
    })
    resp = await authed_client.get("/api/webhooks")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_delete_webhook(authed_client):
    create = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
    })
    wh_id = create.json()["id"]
    resp = await authed_client.delete(f"/api/webhooks/{wh_id}")
    assert resp.status_code == 204

    # Verify it is gone
    list_resp = await authed_client.get("/api/webhooks")
    assert len(list_resp.json()) == 0


@pytest.mark.asyncio
async def test_delete_webhook_not_found(authed_client):
    resp = await authed_client.delete("/api/webhooks/9999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_test_webhook(authed_client):
    create = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
        "secret": "test-secret",
    })
    wh_id = create.json()["id"]

    # Mock the shared, hardened delivery implementation.
    mock_response = AsyncMock()
    mock_response.status_code = 200

    with (
        patch(
            "sentinel.notifications.webhook.httpx.AsyncClient"
        ) as mock_client_cls,
        patch(
            "sentinel.notifications.webhook.validate_public_webhook_destination",
            new=AsyncMock(return_value="https://example.com/hook"),
        ),
    ):
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        resp = await authed_client.post(f"/api/webhooks/{wh_id}/test")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["status_code"] == 200
        assert "delivery_id" in data

        # Verify the correct headers were sent
        call_kwargs = mock_client.post.call_args
        headers = call_kwargs.kwargs.get("headers") or call_kwargs[1].get("headers")
        assert "X-Sentinel-Signature" in headers
        assert headers["X-Sentinel-Event"] == "webhook.test"
        assert "X-Sentinel-Delivery" in headers


@pytest.mark.asyncio
async def test_test_webhook_not_found(authed_client):
    resp = await authed_client.post("/api/webhooks/9999/test")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_create_webhook(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
    })
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_viewer_cannot_delete_webhook(viewer_client):
    viewer, owner = viewer_client
    create = await owner.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created"],
    })
    wh_id = create.json()["id"]
    resp = await viewer.delete(f"/api/webhooks/{wh_id}")
    assert resp.status_code == 403


def test_sign_payload():
    payload = b'{"event": "test"}'
    secret = "my-secret"
    sig = sign_payload(payload, secret)
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    assert sig == expected


@pytest.mark.asyncio
async def test_create_webhook_multiple_events(authed_client):
    resp = await authed_client.post("/api/webhooks", json={
        "url": "https://example.com/hook",
        "events": ["alert.created", "incident.created", "incident.closed"],
    })
    assert resp.status_code == 201
    data = resp.json()
    assert set(data["events"]) == {"alert.created", "incident.created", "incident.closed"}
