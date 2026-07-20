"""Optional APIs must remain inaccessible until their runtime is ready."""

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/alpr/reads",
        "/api/faces/status",
        "/api/parking/status",
        "/api/nl-search?q=person",
    ],
)
async def test_unavailable_optional_api_fails_closed(authed_client, path):
    response = await authed_client.get(path)
    assert response.status_code == 503
    assert response.json()["detail"]
