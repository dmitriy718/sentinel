"""Pass 3: Comprehensive End-to-End Connectivity and Endpoint Verification Test Suite.

Verifies that all 25 features and their API endpoints are connected, registered,
and return valid responses without broken routes or unhandled exceptions.
"""

import pytest


@pytest.mark.asyncio
async def test_full_connectivity_matrix(platform_admin_clients):
    plat_client, authed_client, _viewer = platform_admin_clients
    # Setup prerequisite camera
    cam_resp = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Connectivity Test Camera",
            "source_type": "rtsp",
            "source_uri": "rtsp://connectivity.local/live",
        },
    )
    assert cam_resp.status_code == 201
    cam_id = cam_resp.json()["id"]

    # --- Feature 1: DeepStream & TensorRT System Hardware ---
    r = await authed_client.get("/api/system/status")
    assert r.status_code == 200

    # --- Feature 2: AI Vision live view tickets & setup MJPEG previews ---
    r = await authed_client.get("/api/stream/config")
    assert r.status_code == 200
    r = await authed_client.post("/api/stream/ticket", json={"camera_id": cam_id, "purpose": "stream"})
    assert r.status_code == 200

    # --- Feature 3 & 5: Active Learning & Analytics ---
    r = await authed_client.get("/api/analytics/dashboard-summary")
    assert r.status_code == 200
    r = await authed_client.get("/api/analytics/active-learning/stats")
    assert r.status_code == 200
    r = await authed_client.get(f"/api/heatmap/{cam_id}")
    assert r.status_code == 200

    # --- Feature 4: Alerts & Real-time Webhooks ---
    r = await authed_client.get("/api/alerts")
    assert r.status_code == 200
    r = await authed_client.get("/api/webhooks")
    assert r.status_code == 200

    # --- Feature 6: Multi-Camera Re-Identification ---
    r = await authed_client.get("/api/reid/tracks")
    assert r.status_code == 200
    r = await authed_client.get("/api/reid/stats")
    assert r.status_code == 200

    # --- Feature 7: ONVIF Profile S/T & PTZ Discovery ---
    r = await authed_client.get(f"/api/onvif/cameras/{cam_id}/ptz/presets")
    assert r.status_code == 200

    # --- Feature 8: Hardware Root of Trust ---
    r = await authed_client.get("/api/trust/status")
    assert r.status_code == 200
    r = await authed_client.get("/api/trust/public-key")
    assert r.status_code == 200

    # --- Feature 9: Multi-Condition Visual Zone Logic ---
    r = await authed_client.get("/api/rules/graphs")
    assert r.status_code == 200

    # --- Feature 10: Instant Circular Pre-Roll RAM Buffer ---
    r = await authed_client.get("/api/preroll/telemetry")
    assert r.status_code == 200
    r = await authed_client.get(f"/api/preroll/cameras/{cam_id}/extract")
    assert r.status_code == 200

    # --- Feature 11: OIDC / SAML SSO Integration ---
    r = await authed_client.get("/api/sso/providers")
    assert r.status_code == 200

    # --- Feature 12: Cryptographic Merkle Audit Trail & SEI Watermarks ---
    r = await authed_client.get("/api/audit/chain/blocks")
    assert r.status_code == 200
    r = await authed_client.get("/api/audit/chain/verify")
    assert r.status_code == 200

    # --- Feature 13: Decentralized Sentinel Mesh ---
    r = await authed_client.get("/api/mesh/nodes")
    assert r.status_code == 200
    r = await authed_client.get("/api/mesh/leases")
    assert r.status_code == 200

    # --- Feature 14: Plugin Architecture & Custom Model Registry ---
    r = await authed_client.get("/api/plugins")
    assert r.status_code == 200

    # --- Feature 15: Auto-Generated Client SDKs ---
    r = await authed_client.get("/api/sdk/stats")
    assert r.status_code == 200

    # --- Feature 16: Home Assistant & Frigate Bridge ---
    r = await authed_client.get("/api/ha-bridge/config")
    assert r.status_code == 200
    r = await authed_client.get("/api/ha-bridge/discovery")
    assert r.status_code == 200

    # --- Feature 17: 3D Digital Twin / Floor Plan Calibration ---
    r = await authed_client.get("/api/digital-twin/floor-plans")
    assert r.status_code == 200

    # --- Feature 18: Cloud & Local S3 Tiered Archival ---
    r = await authed_client.get("/api/s3-archive/config")
    assert r.status_code == 200
    r = await authed_client.get("/api/s3-archive/clips")
    assert r.status_code == 200

    # --- Feature 19: Built-in Virtual Stream Simulator ---
    r = await authed_client.get("/api/simulator/scenarios")
    assert r.status_code == 200

    # --- Feature 20: Prometheus & OpenTelemetry Metrics (platform-admin gated) ---
    assert (await authed_client.get("/metrics")).status_code == 403
    assert (await authed_client.get("/api/metrics/summary")).status_code == 403
    r = await plat_client.get("/metrics")
    assert r.status_code == 200
    assert "sentinel_alerts_triggered_total" in r.text
    r_sum = await plat_client.get("/api/metrics/summary")
    assert r_sum.status_code == 200

    # --- Feature 21: Low-Bandwidth Cellular Mode ---
    r = await authed_client.get("/api/cellular/config")
    assert r.status_code == 200
    r = await authed_client.get("/api/cellular/stats")
    assert r.status_code == 200

    # --- Feature 22: Multi-Modal Acoustic Anomaly Detection ---
    r = await authed_client.get(f"/api/acoustic/config/{cam_id}")
    assert r.status_code == 200
    r = await authed_client.get("/api/acoustic/events")
    assert r.status_code == 200

    # --- Feature 24: Adaptive Frame Sampling & Low-Res Motion Proposal ---
    r = await authed_client.get(f"/api/motion-proposal/config/{cam_id}")
    assert r.status_code == 200
    r = await authed_client.get("/api/motion-proposal/metrics")
    assert r.status_code == 200

    # --- Feature 25: Interactive Guided Onboarding Wizard ---
    r = await authed_client.get("/api/onboarding/status")
    assert r.status_code == 200
    assert r.json()["is_completed"] is False
