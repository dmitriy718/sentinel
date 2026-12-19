"""Sentinel 4.0 Task 22 tests (F4.20): PG HA pooling parity, Compose overlay, SDK v4 & 4.0.0 sync."""

from __future__ import annotations

import zipfile
import io

import pytest

from sentinel.models.base import get_engine
from sentinel.sdk.generator import global_sdk_generator
from sentinel.version import API_VERSION, __version__


def test_version_and_sdk_v4_generation():
    parts = __version__.split(".")
    assert len(parts) == 3 and all(p.isdigit() for p in parts)
    assert API_VERSION == f"{parts[0]}.{parts[1]}"

    py_files = global_sdk_generator.generate_python_sdk()
    assert f'version = "{__version__}"' in py_files["pyproject.toml"]
    assert "verify_c2pa" in py_files["sentinel_client/client.py"]
    assert "predict_handover" in py_files["sentinel_client/client.py"]

    ts_files = global_sdk_generator.generate_typescript_sdk()
    assert f'"version": "{__version__}"' in ts_files["package.json"]
    assert "verifyC2pa" in ts_files["src/client.ts"]

    zip_bytes = global_sdk_generator.build_zip_bundle("python")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        assert "sentinel-python-sdk/pyproject.toml" in zf.namelist()


def test_get_engine_postgresql_ha_pooling_params(monkeypatch):
    captured = {}

    def _fake_create_async_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("sentinel.models.base.create_async_engine", _fake_create_async_engine)
    get_engine("postgresql+asyncpg://sentinel:pw@postgres:5432/sentinel")
    assert captured["kwargs"]["pool_pre_ping"] is True
    assert captured["kwargs"]["pool_size"] == 12
    assert captured["kwargs"]["max_overflow"] == 24


@pytest.mark.asyncio
async def test_sdk_stats_and_bundle_api(authed_client):
    stats = await authed_client.get("/api/sdk/stats")
    assert stats.status_code == 200
    assert stats.json()["generator_version"] == __version__
    assert stats.json()["sdk_version"] == __version__

    bundle = await authed_client.get("/api/sdk/bundle/python")
    assert bundle.status_code == 200
    assert bundle.headers["content-type"] == "application/zip"
