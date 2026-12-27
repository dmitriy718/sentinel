"""GPU-only inference guard and the camera bridge discovery API."""

from __future__ import annotations

import secrets
import sys
import types

import httpx
import pytest

from sentinel.api import camera_bridge
from sentinel.inference import gpu as gpu_mod

# Random per run, so no credential-looking literal lives in the repo.
_BRIDGE_USER = f"user-{secrets.token_hex(4)}"
_BRIDGE_PW = secrets.token_urlsafe(12)
_WRONG_PW = secrets.token_urlsafe(12)



def _fake_torch(*, available: bool, cuda: str | None = "12.8", arch=("sm_120",), cap=(12, 0), kernel_ok=True):
    torch = types.ModuleType("torch")
    torch.version = types.SimpleNamespace(cuda=cuda)
    torch.__version__ = "2.11.0+cu128"

    class _Cuda:
        @staticmethod
        def is_available():
            return available

        @staticmethod
        def device_count():
            return 1 if available else 0

        @staticmethod
        def get_device_capability(_i):
            return cap

        @staticmethod
        def get_arch_list():
            return list(arch)

        @staticmethod
        def synchronize(_i):
            return None

        @staticmethod
        def get_device_properties(_i):
            return types.SimpleNamespace(name="NVIDIA GeForce RTX 5060 Laptop GPU", total_memory=8 * 1024**3)

    torch.cuda = _Cuda()

    class _Tensor:
        def __matmul__(self, other):
            return self

        def sum(self):
            return self

        def item(self):
            return 64.0

    def ones(*_a, **_k):
        if not kernel_ok:
            raise RuntimeError("no kernel image is available for execution on the device")
        return _Tensor()

    torch.ones = ones
    return torch


def test_require_gpu_refuses_cpu_only_torch(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(available=False, cuda=None))
    with pytest.raises(gpu_mod.GPUUnavailableError, match="no CUDA support"):
        gpu_mod.require_gpu()


def test_require_gpu_refuses_missing_device(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(available=False))
    with pytest.raises(gpu_mod.GPUUnavailableError, match="no CUDA device"):
        gpu_mod.require_gpu()


def test_require_gpu_refuses_unsupported_architecture(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(available=True, arch=("sm_80", "sm_90")))
    with pytest.raises(gpu_mod.GPUUnavailableError, match="sm_120 is not supported"):
        gpu_mod.require_gpu()


def test_require_gpu_refuses_when_kernel_fails(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(available=True, kernel_ok=False))
    with pytest.raises(gpu_mod.GPUUnavailableError, match="kernel test failed"):
        gpu_mod.require_gpu()


def test_require_gpu_reports_device(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(available=True))
    info = gpu_mod.require_gpu()
    assert info.name.startswith("NVIDIA")
    assert info.compute_capability == "12.0"
    assert info.total_memory_mb == 8192


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, ex=None):
        self.store[key] = value


def test_status_round_trip():
    r = _FakeRedis()
    gpu_mod.publish_status(r, "gpu_unavailable", reason="no CUDA device is visible")
    status = gpu_mod.read_status(r.store[gpu_mod.STATUS_KEY])
    assert status["state"] == "gpu_unavailable" and status["gpu"] is None


@pytest.mark.asyncio
async def test_readiness_reports_gpu_unavailable(authed_client, monkeypatch):
    import json

    from sentinel.api import system as system_api

    class _R:
        async def ping(self):
            return True

        async def get(self, key):
            return json.dumps({"state": "gpu_unavailable", "reason": "GPU required for inference: no CUDA device is visible"})

        async def mget(self, keys):
            return [None for _ in keys]

        async def aclose(self):
            return None

    monkeypatch.setattr(system_api.redis_async, "from_url", lambda *a, **k: _R())
    res = await authed_client.get("/api/system/readiness")
    check = next(c for c in res.json()["checks"] if c["key"] == "gpu")
    assert check["ready"] is False
    assert "no CUDA device" in check["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["8.8.8.8", "127.0.0.1", "169.254.1.1", "0.0.0.0"])
async def test_bridge_rejects_non_private_hosts(host):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await camera_bridge.resolve_private_host(host)
    assert exc.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["192.168.0.99", "10.1.2.3", "100.98.72.92", "172.16.5.5"])
async def test_bridge_allows_lan_and_tailscale(host):
    assert await camera_bridge.resolve_private_host(host) == host


def _mock_bridge(monkeypatch, *, status_code=200, items=None):
    from contextlib import asynccontextmanager

    seen = {}
    original_stream = httpx.AsyncClient.stream

    @asynccontextmanager
    async def fake_stream(self, method, url, *args, auth=None, **kwargs):
        if not str(url).startswith("http://") or ":9997/" not in str(url):
            async with original_stream(self, method, url, *args, auth=auth, **kwargs) as resp:
                yield resp
            return
        seen["url"], seen["auth"] = url, auth
        payload = {"items": items if items is not None else [
            {"name": "cam1", "ready": True, "tracks": ["H264"]},
            {"name": "cam2", "ready": False, "tracks": []},
            {"name": "../evil", "ready": True},
        ]}
        yield httpx.Response(status_code, json=payload, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx.AsyncClient, "stream", fake_stream)
    return seen


@pytest.mark.asyncio
async def test_bridge_discover_lists_streams(authed_client, monkeypatch):
    seen = _mock_bridge(monkeypatch)
    res = await authed_client.post(
        "/api/camera-bridge/discover",
        json={"host": "192.168.0.99", "username": _BRIDGE_USER, "password": _BRIDGE_PW},
    )
    assert res.status_code == 200, res.text
    assert [s["path"] for s in res.json()["streams"]] == ["cam1", "cam2"]
    assert seen["url"] == "http://192.168.0.99:9997/v3/paths/list"
    assert seen["auth"] == (_BRIDGE_USER, _BRIDGE_PW)


@pytest.mark.asyncio
async def test_bridge_wrong_password(authed_client, monkeypatch):
    _mock_bridge(monkeypatch, status_code=401)
    res = await authed_client.post(
        "/api/camera-bridge/discover",
        json={"host": "192.168.0.99", "username": _BRIDGE_USER, "password": _WRONG_PW},
    )
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_bridge_add_creates_encrypted_rtsp_cameras(authed_client, monkeypatch):
    _mock_bridge(monkeypatch)
    res = await authed_client.post(
        "/api/camera-bridge/add",
        json={
            "host": "192.168.0.99", "username": _BRIDGE_USER, "password": _BRIDGE_PW,
            "cameras": [{"path": "cam1", "name": "Front Door"}, {"path": "cam2", "name": "Back Door"}],
        },
    )
    assert res.status_code == 201, res.text
    listed = (await authed_client.get("/api/cameras")).json()
    names = {c["name"]: c for c in listed}
    assert {"Front Door", "Back Door"} <= set(names)
    assert names["Front Door"]["source_type"] == "rtsp"
    assert _BRIDGE_PW not in names["Front Door"]["source_uri"]


@pytest.mark.asyncio
async def test_bridge_add_rejects_unshared_path(authed_client, monkeypatch):
    _mock_bridge(monkeypatch)
    res = await authed_client.post(
        "/api/camera-bridge/add",
        json={"host": "192.168.0.99", "username": _BRIDGE_USER, "password": _BRIDGE_PW,
              "cameras": [{"path": "cam9", "name": "Ghost"}]},
    )
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_bridge_viewer_forbidden(viewer_client, monkeypatch):
    viewer, _owner = viewer_client
    _mock_bridge(monkeypatch)
    res = await viewer.post(
        "/api/camera-bridge/discover",
        json={"host": "192.168.0.99", "username": _BRIDGE_USER, "password": _BRIDGE_PW},
    )
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_bridge_script_download(authed_client):
    res = await authed_client.get("/api/camera-bridge/script")
    assert res.status_code == 200
    assert b"Sentinel Camera Bridge" in res.content


def _load_bridge_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "camera_bridge.py"
    spec = importlib.util.spec_from_file_location("camera_bridge_script", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("mjpeg", [True, False])
def test_bridge_ffmpeg_command_uses_tcp_small_packets_and_mjpeg(monkeypatch, mjpeg):
    bridge = _load_bridge_script()
    monkeypatch.setattr(bridge.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(bridge, "_supports_mjpeg", lambda _dev, _ff: mjpeg)
    camera = bridge.Camera(device="/dev/video0", name="Test Cam", bus="usb-1")
    cmd = bridge._ffmpeg_command(camera, "cam1", {"publish_password": _BRIDGE_PW}, 1280, 720, 15)
    assert "-rtsp_transport tcp" in cmd
    assert "-pkt_size 1400" in cmd
    assert "-loglevel fatal" in cmd
    assert ("-input_format mjpeg" in cmd) is mjpeg
    assert cmd.endswith(f"rtsp://publisher:{_BRIDGE_PW}@127.0.0.1:8554/cam1")
