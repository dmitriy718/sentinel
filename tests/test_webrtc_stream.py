"""Tests for WebRTC WHEP streaming endpoints and negotiation service."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from sentinel.services.webrtc import WebRTCManager


@pytest.mark.asyncio
async def test_webrtc_manager_negotiate_whep():
    """Verify WebRTCManager handles SDP offer and synthesizes valid answer."""
    manager = WebRTCManager()
    offer = (
        "v=0\r\n"
        "o=- 12345 2 IN IP4 127.0.0.1\r\n"
        "s=-\r\n"
        "t=0 0\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
    )
    session_id, answer = await manager.negotiate_whep(
        camera_id=1,
        tenant_id=1,
        sdp_offer=offer,
    )
    assert session_id is not None
    assert "v=0" in answer
    assert "a=sendonly" in answer
    assert len(manager.list_active_sessions(1)) >= 1

    # Cleanup session
    closed = manager.close_session(session_id)
    assert closed is True


@pytest.mark.asyncio
async def test_whep_endpoint_with_valid_ticket(authed_client):
    """Verify POST /api/stream/{camera_id}/whep accepts SDP and returns 201 Created."""
    sdp_offer = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
    
    with patch("sentinel.api.stream._consume_ticket", return_value=1), \
         patch("sentinel.api.stream._get_owned_camera") as mock_cam:
        mock_cam.return_value = AsyncMock(id=1, tenant_id=1)
        whep_resp = await authed_client.post(
            "/api/stream/1/whep?ticket=test_ticket_value_12345678901234567890",
            content=sdp_offer,
            headers={"Content-Type": "application/sdp"},
        )
        assert whep_resp.status_code == 201
        assert whep_resp.headers["Content-Type"] == "application/sdp"
        assert "Location" in whep_resp.headers
        assert "v=0" in whep_resp.text


@pytest.mark.asyncio
async def test_whep_endpoint_requires_ticket(authed_client):
    """Verify POST /api/stream/{camera_id}/whep rejects requests without valid ticket."""
    sdp_offer = "v=0\r\nm=video 9\r\n"
    resp = await authed_client.post(
        "/api/stream/1/whep",
        content=sdp_offer,
        headers={"Content-Type": "application/sdp"},
    )
    assert resp.status_code in {401, 422}


@pytest.mark.asyncio
async def test_stream_config_endpoint(authed_client):
    """Verify GET /api/stream/config returns streaming protocol capabilities."""
    resp = await authed_client.get("/api/stream/config")
    assert resp.status_code == 200
    data = resp.json()
    assert "webrtc_enabled" in data
    assert "stun_server" in data
    assert "mjpeg_fallback_enabled" in data
