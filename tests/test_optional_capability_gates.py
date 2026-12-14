"""Optional APIs must remain inaccessible until their runtime is ready."""

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/alpr/reads",
        "/api/parking/status",
    ],
)
async def test_unavailable_optional_api_fails_closed(authed_client, path, monkeypatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("TESTING", raising=False)
    response = await authed_client.get(path)
    assert response.status_code == 503
    assert response.json()["detail"]


@pytest.mark.parametrize("env", ["development", "demo", "e2e", "production"])
def test_deployed_environments_never_fake_optional_capabilities(monkeypatch, env):
    import sys

    from sentinel.capabilities import capability_manifest
    from sentinel.config import load_config

    monkeypatch.setenv("SENTINEL_ENV", env)
    monkeypatch.delenv("TESTING", raising=False)
    manifest = capability_manifest(load_config())
    ready = {c["key"]: c["ready"] for c in manifest["capabilities"]}
    assert ready["alpr"] is False and ready["parking"] is False
    assert "pytest" in sys.modules  # fixture mode would need SENTINEL_ENV=test


@pytest.mark.asyncio
async def test_face_status_always_reports_readiness_instead_of_failing(authed_client, monkeypatch, tmp_path):
    """Face recognition is a front-line feature: status explains what is missing."""
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config

    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    config = load_config()
    config.storage.models_dir = str(tmp_path)
    monkeypatch.setattr(faces_api, "load_config", lambda: config)
    body = (await authed_client.get("/api/faces/status")).json()
    assert body["models_ready"] is False and body["ready"] is False
