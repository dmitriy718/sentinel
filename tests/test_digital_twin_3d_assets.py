"""Sentinel 4.0 Task 21 tests (F4.19): 3D Digital Twin GLB/PNG upload & Replay Wall API."""

from __future__ import annotations

import base64

import pytest


@pytest.mark.asyncio
async def test_digital_twin_asset_magic_validation_and_nosniff_download(authed_client, viewer_client):
    viewer, _ = viewer_client
    fake_glb = b"glTF\x02\x00\x00\x00\x20\x00\x00\x00" + b"\x00" * 20
    denied = await viewer.post(
        "/api/digital-twin/assets",
        json={"filename": "site.glb", "payload_base64": base64.b64encode(fake_glb).decode("ascii")},
    )
    assert denied.status_code == 403

    # Reject HTML/SVG polyglot pretending to be an image or glb
    bad_svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    rejected = await authed_client.post(
        "/api/digital-twin/assets",
        json={"filename": "bad.svg", "payload_base64": base64.b64encode(bad_svg).decode("ascii")},
    )
    assert rejected.status_code in {415, 422}

    created = await authed_client.post(
        "/api/digital-twin/assets",
        json={"filename": "facility.glb", "payload_base64": base64.b64encode(fake_glb).decode("ascii")},
    )
    assert created.status_code == 201
    aid = created.json()["id"]
    assert created.json()["media_type"] == "model/gltf-binary"

    dl = await authed_client.get(f"/api/digital-twin/assets/{aid}")
    assert dl.status_code == 200
    assert dl.content == fake_glb
    assert dl.headers.get("x-content-type-options") == "nosniff"
    assert "sandbox" in (dl.headers.get("content-security-policy") or "")


@pytest.mark.asyncio
async def test_incident_replay_timeline_endpoint(authed_client):
    inc = await authed_client.post(
        "/api/incidents",
        json={"title": "Multi-cam dock sequence", "description": "Dock tracking", "alert_ids": []},
    )
    assert inc.status_code == 201
    inc_id = inc.json()["id"]

    res = await authed_client.get(f"/api/incidents/{inc_id}/replay-timeline")
    assert res.status_code == 200
    body = res.json()
    assert body["incident_id"] == inc_id
    assert isinstance(body["events"], list)
    assert "duration_s" in body
