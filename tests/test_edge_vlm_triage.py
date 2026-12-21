"""Sentinel 4.0/4.5 Rank 21 tests (F4.07 / F-10): Edge VLM forensic triage, retained frames, real local HTTP dispatch & no-cache-on-failure."""

from __future__ import annotations

import ast
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import cv2
from cryptography.fernet import Fernet
import httpx
import numpy as np
from pydantic import ValidationError
import pytest
from sqlalchemy import select

from sentinel.api import incidents as incidents_mod
from sentinel.capabilities import capability_manifest
from sentinel.config import SentinelConfig, VLMConfig
from sentinel.gpu_runtime.coordinator import GPUWorkerCoordinator
from sentinel.gpu_runtime.vram_ledger import (
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
    reset_default_vram_ledger,
)
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.services.edge_vlm import (
    EdgeVLMTriageService,
    redact_banned_words,
    validate_local_vlm_endpoint,
)
from sentinel.services.incident_frames import load_incident_retained_frames
from sentinel.utils.security import get_device_key, hash_password


class _FakeRedisCoordinatorStore:
    """Minimal in-memory Redis subset supporting GPUWorkerCoordinator tests."""

    def __init__(self) -> None:
        self._kv: dict[str, Any] = {}
        self._hashes: dict[str, dict[str, Any]] = {}
        self._zsets: dict[str, dict[str, float]] = {}

    def get(self, key: str) -> Any:
        return self._kv.get(key)

    def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self._kv[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self._kv:
                del self._kv[key]
                removed += 1
        return removed

    def hset(self, key: str, field: str, value: Any) -> int:
        bucket = self._hashes.setdefault(key, {})
        existed = field in bucket
        bucket[field] = value
        return 0 if existed else 1

    def hget(self, key: str, field: str) -> Any:
        return self._hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self._hashes.get(key, {}))

    def hdel(self, key: str, *fields: str) -> int:
        bucket = self._hashes.get(key, {})
        removed = 0
        for fld in fields:
            if fld in bucket:
                del bucket[fld]
                removed += 1
        return removed

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        zset = self._zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if member not in zset:
                added += 1
            zset[member] = float(score)
        return added

    def zrem(self, key: str, *members: str) -> int:
        zset = self._zsets.get(key, {})
        removed = 0
        for member in members:
            if member in zset:
                del zset[member]
                removed += 1
        return removed

    def zrange(self, key: str, start: int, end: int, *, withscores: bool = False) -> list[Any]:
        zset = self._zsets.get(key, {})
        items = sorted(zset.items(), key=lambda kv: kv[1])
        if end < 0:
            sliced = items[start:]
        else:
            sliced = items[start : end + 1]
        if withscores:
            return list(sliced)
        return [k for k, _ in sliced]

    def zrangebyscore(self, key: str, min_score: Any, max_score: Any) -> list[str]:
        zset = self._zsets.get(key, {})
        lo = float("-inf") if str(min_score) == "-inf" else float(min_score)
        hi = float("inf") if str(max_score) == "+inf" else float(max_score)
        return [k for k, s in sorted(zset.items(), key=lambda kv: kv[1]) if lo <= s <= hi]

    def pipeline(self) -> "_FakePipeline":
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, store: _FakeRedisCoordinatorStore) -> None:
        self._store = store
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._queued = False

    def __enter__(self) -> "_FakePipeline":
        return self

    def __exit__(self, *_args: Any) -> None:
        self._ops.clear()

    def watch(self, *_keys: str) -> None:
        return None

    def unwatch(self) -> None:
        return None

    def multi(self) -> None:
        self._queued = True

    def get(self, key: str) -> Any:
        return self._store.get(key)

    def zrangebyscore(self, key: str, lo: Any, hi: Any) -> list[str]:
        return self._store.zrangebyscore(key, lo, hi)

    def set(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("set", args, kwargs))
            return self
        return self._store.set(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("delete", args, kwargs))
            return self
        return self._store.delete(*args, **kwargs)

    def hset(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("hset", args, kwargs))
            return self
        return self._store.hset(*args, **kwargs)

    def hdel(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("hdel", args, kwargs))
            return self
        return self._store.hdel(*args, **kwargs)

    def zadd(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("zadd", args, kwargs))
            return self
        return self._store.zadd(*args, **kwargs)

    def zrem(self, *args: Any, **kwargs: Any) -> Any:
        if self._queued:
            self._ops.append(("zrem", args, kwargs))
            return self
        return self._store.zrem(*args, **kwargs)

    def execute(self) -> list[Any]:
        results = [getattr(self._store, name)(*args, **kwargs) for name, args, kwargs in self._ops]
        self._ops.clear()
        self._queued = False
        return results


def _write_test_jpeg(path: Path, color_bgr: tuple[int, int, int] = (200, 180, 160)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.full((64, 64, 3), color_bgr, dtype=np.uint8)
    ok = cv2.imwrite(str(path), img)
    assert ok


def _write_test_video(path: Path, frame_count: int = 8) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(
        str(path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        5.0,
        (64, 48),
    )
    assert writer.isOpened()
    try:
        for i in range(frame_count):
            val = min(255, 20 + i * 25)
            writer.write(np.full((48, 64, 3), (val, 120, 200), dtype=np.uint8))
    finally:
        writer.release()


def _start_loopback_vlm_server(
    handler_fn,
) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            status_code, body = handler_fn(payload)
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://{host}:{port}/v1/triage"


def test_edge_vlm_enforces_8gb_exclusivity_and_privacy_isolation():
    for module_rel in ("sentinel/services/edge_vlm.py", "sentinel/services/incident_frames.py"):
        src = (Path(__file__).resolve().parent.parent / module_rel).read_text()
        assert "Local VLM sidecar dispatch ready" not in src
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("sentinel.faces")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("sentinel.faces")

    # Never allows external cloud or link-local metadata VLM endpoints
    for blocked in (
        "https://api.openai.com/v1/chat/completions",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0:8090/v1/triage",
        "ftp://127.0.0.1:8090/v1/triage",
    ):
        with pytest.raises(ValueError):
            validate_local_vlm_endpoint(blocked)
        with pytest.raises(ValueError):
            EdgeVLMTriageService(local_endpoint=blocked)
        with pytest.raises(ValidationError):
            VLMConfig(enabled=True, local_endpoint=blocked)

    validate_local_vlm_endpoint("http://127.0.0.1:8090/v1/chat/completions")
    validate_local_vlm_endpoint("http://localhost:11434/api/chat")
    validate_local_vlm_endpoint("http://vlm-worker:8080/v1/triage")

    # 8 GB ledger with live YOLO active refuses co-resident VLM calmly unless suspend_mode=True
    ledger_8g = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger_8g.reserve(SLOT_YOLO_PYTORCH, "yolo", 512)
    svc = EdgeVLMTriageService(
        vram_ledger=ledger_8g,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {"summary": "Two people near doorway.", "severity_hint": "medium"},
    )
    skipped = svc.triage_incident(incident_id=10, frames=[np.zeros((32, 32, 3), dtype=np.uint8)])
    assert skipped["status"] == "skipped_vram_exclusive"
    assert skipped["frames_evaluated"] == 0
    assert ledger_8g.allocated_mb == 512  # undisturbed

    # Suspended mode without GPUWorkerCoordinator MUST fail closed
    ledger_8g.release(SLOT_YOLO_PYTORCH, "yolo")
    denied_no_coord = svc.triage_incident(
        incident_id=10,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
    )
    assert denied_no_coord["status"] == "skipped_vram_exclusive"
    assert denied_no_coord["reason"] == "gpu_coordinator_required_for_suspend"
    assert denied_no_coord["frames_evaluated"] == 0
    assert denied_no_coord["vram_exclusive"] is True

    # Suspended mode with an active GPUWorkerCoordinator runs cleanly and releases VLM VRAM
    coord_8g = GPUWorkerCoordinator(_FakeRedisCoordinatorStore(), gpu_uuid="gpu-0")
    svc_with_coord = EdgeVLMTriageService(
        vram_ledger=ledger_8g,
        gpu_coordinator=coord_8g,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {"summary": "Two people near doorway.", "severity_hint": "medium"},
    )
    ok_susp = svc_with_coord.triage_incident(
        incident_id=10,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
    )
    assert ok_susp["status"] == "completed"
    assert ok_susp["frames_evaluated"] == 1
    assert ok_susp["vram_exclusive"] is True
    assert ledger_8g.allocated_mb == 0

    # >= 14 GB / 16 GB SKU allows co-resident triage while YOLO active
    ledger_16g = VRAMLedger(total_memory_mb=16384, device_index=0)
    ledger_16g.reserve(SLOT_YOLO_PYTORCH, "yolo", 512)
    svc_16g = EdgeVLMTriageService(
        vram_ledger=ledger_16g,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {
            "summary": "Possible violent person approaching crate near exit.",
            "severity_hint": "high",
        },
    )
    out = svc_16g.triage_incident(
        incident_id=11,
        frames=[
            np.full((64, 64, 3), 180, dtype=np.uint8),
            np.full((64, 64, 3), 150, dtype=np.uint8),
        ],
        face_boxes=[(10, 10, 20, 20)],
    )
    assert out["status"] == "completed"
    assert out["frames_evaluated"] == 2
    assert out["anonymized_faces"] is True
    # Banned words must be sanitized cleanly
    assert "violent" not in out["summary"].lower()
    assert ledger_16g.allocated_mb == 512


def test_banned_word_redaction():
    cleaned = redact_banned_words("Suspect shows violent intent toward staff")
    assert "violent" not in cleaned.lower()


def test_vlm_config_and_capability_probe():
    default_cfg = SentinelConfig()
    assert default_cfg.vlm.enabled is False
    assert default_cfg.vlm.local_endpoint is None
    assert default_cfg.vlm.model_id == "local-vlm"
    assert default_cfg.vlm.max_frames == 4
    assert default_cfg.vlm.timeout_s == 30.0
    assert default_cfg.vlm.vram_budget_mb == 2048

    with pytest.raises(ValidationError):
        VLMConfig(max_frames=0)
    with pytest.raises(ValidationError):
        VLMConfig(max_frames=9)

    caps_off = {c["key"]: c for c in capability_manifest(default_cfg)["capabilities"]}
    assert caps_off["vlm_triage"]["ready"] is False

    enabled_no_ep = SentinelConfig(vlm=VLMConfig(enabled=True, local_endpoint=None))
    caps_no_ep = {c["key"]: c for c in capability_manifest(enabled_no_ep)["capabilities"]}
    assert caps_no_ep["vlm_triage"]["ready"] is False

    enabled_local = SentinelConfig(
        vlm=VLMConfig(enabled=True, local_endpoint="http://127.0.0.1:8090/v1/triage")
    )
    caps_ready = {c["key"]: c for c in capability_manifest(enabled_local)["capabilities"]}
    assert caps_ready["vlm_triage"]["available"] is True
    assert caps_ready["vlm_triage"]["ready"] is True
    assert caps_ready["vlm_triage"]["reason"] is None


def test_edge_vlm_suspend_mode_uses_gpu_coordinator():
    store = _FakeRedisCoordinatorStore()
    now = [1000.0]

    def _clock() -> float:
        return now[0]

    def _sleep(dt: float) -> None:
        now[0] += dt

    coord = GPUWorkerCoordinator(store, gpu_uuid="gpu-0", clock=_clock, sleep_fn=_sleep)
    coord.register_worker("inference-1", role="inference", ttl_s=60.0)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.reserve(SLOT_YOLO_PYTORCH, "yolo", 512)

    # 1. Fail-closed when live worker never ACKs pause
    svc = EdgeVLMTriageService(
        vram_ledger=ledger,
        gpu_coordinator=coord,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {"summary": "Person near gate.", "severity_hint": "low"},
    )
    timed_out = svc.triage_incident(
        incident_id=77,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
        pause_deadline_s=0.05,
    )
    assert timed_out["status"] == "skipped_vram_exclusive"
    assert timed_out["frames_evaluated"] == 0
    assert ledger.allocated_mb == 512  # live slot untouched on timeout

    # 2. Succeeds when live worker ACKs pause, then restores live slot and releases pause
    def _ack_on_sleep(dt: float) -> None:
        coord.ack_pause_if_requested("inference-1")
        now[0] += dt

    coord._sleep = _ack_on_sleep
    ok = svc.triage_incident(
        incident_id=78,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
        pause_deadline_s=0.2,
    )
    assert ok["status"] == "completed"
    assert ok["frames_evaluated"] == 1
    assert ok["vram_exclusive"] is True
    assert ledger.allocated_mb == 512  # live slot restored cleanly
    assert coord.active_pause_request() is None


def test_edge_vlm_http_error_timeout_and_external_rejection():
    frame = np.full((64, 64, 3), 128, dtype=np.uint8)

    # HTTP 500 -> failed, frames_evaluated == 0
    transport_500 = httpx.MockTransport(lambda _req: httpx.Response(500, json={"error": "boom"}))
    svc_500 = EdgeVLMTriageService(
        local_endpoint="http://127.0.0.1:8090/v1/triage",
        http_transport=transport_500,
    )
    res_500 = svc_500.triage_incident(incident_id=1, frames=[frame])
    assert res_500["status"] == "failed"
    assert res_500["frames_evaluated"] == 0
    assert "500" in res_500["reason"]

    # Timeout -> failed, frames_evaluated == 0
    def _raise_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=req)

    svc_timeout = EdgeVLMTriageService(
        local_endpoint="http://127.0.0.1:8090/v1/triage",
        http_transport=httpx.MockTransport(_raise_timeout),
    )
    res_to = svc_timeout.triage_incident(incident_id=2, frames=[frame])
    assert res_to["status"] == "failed"
    assert res_to["frames_evaluated"] == 0
    assert res_to["reason"] == "local_vlm_timeout"

    # Malformed non-JSON response -> failed, frames_evaluated == 0
    transport_bad = httpx.MockTransport(lambda _req: httpx.Response(200, text="not-json"))
    svc_bad = EdgeVLMTriageService(
        local_endpoint="http://127.0.0.1:8090/v1/triage",
        http_transport=transport_bad,
    )
    res_bad = svc_bad.triage_incident(incident_id=3, frames=[frame])
    assert res_bad["status"] == "failed"
    assert res_bad["frames_evaluated"] == 0

    # Redirect (302) is NOT followed -> failed
    transport_redir = httpx.MockTransport(
        lambda _req: httpx.Response(302, headers={"Location": "https://api.openai.com/v1/chat"})
    )
    svc_redir = EdgeVLMTriageService(
        local_endpoint="http://127.0.0.1:8090/v1/triage",
        http_transport=transport_redir,
    )
    res_redir = svc_redir.triage_incident(incident_id=4, frames=[frame])
    assert res_redir["status"] == "failed"
    assert res_redir["frames_evaluated"] == 0

    # Mutating local_endpoint post-init to an external URL is still blocked at dispatch
    svc_mut = EdgeVLMTriageService(local_endpoint="http://127.0.0.1:8090/v1/triage")
    svc_mut.local_endpoint = "https://api.openai.com/v1/chat/completions"
    with pytest.raises(ValueError, match="local"):
        svc_mut.triage_incident(incident_id=5, frames=[frame])


@pytest.mark.asyncio
async def test_load_incident_retained_frames_tenant_isolation_video_encrypted_and_corrupt(tmp_path):
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    clips_dir = tmp_path / "clips"
    cfg = SentinelConfig(environment="production")
    cfg.storage.clips_dir = str(clips_dir)

    try:
        async for session in get_session(engine):
            t1 = Tenant(name="Tenant 1", slug="t1")
            t2 = Tenant(name="Tenant 2", slug="t2")
            session.add_all([t1, t2])
            await session.flush()

            cam1 = Camera(tenant_id=t1.id, name="C1", source_type="usb", source_uri="/dev/video0")
            cam2 = Camera(tenant_id=t2.id, name="C2", source_type="usb", source_uri="/dev/video1")
            session.add_all([cam1, cam2])
            await session.flush()

            # Tenant 1 valid video clip, encrypted snapshot, corrupt file, and symlink escape
            video_path = clips_dir / str(t1.id) / "clip1.avi"
            _write_test_video(video_path, frame_count=10)

            raw_jpg = clips_dir / str(t1.id) / "raw_tmp.jpg"
            _write_test_jpeg(raw_jpg, (50, 100, 150))
            enc_snap = clips_dir / str(t1.id) / "snap2.jpg.enc"
            enc_snap.write_bytes(Fernet(get_device_key()).encrypt(raw_jpg.read_bytes()))
            raw_jpg.unlink()

            corrupt_path = clips_dir / str(t1.id) / "corrupt.jpg"
            corrupt_path.write_bytes(b"not-a-valid-image-or-video")

            outside_file = tmp_path / "outside.jpg"
            _write_test_jpeg(outside_file, (10, 20, 30))
            symlink_path = clips_dir / str(t1.id) / "escape.jpg"
            symlink_path.symlink_to(outside_file)

            # Tenant 2 snapshot that Tenant 1 must never read
            t2_snap = clips_dir / str(t2.id) / "secret.jpg"
            _write_test_jpeg(t2_snap, (250, 10, 10))

            a1 = Alert(
                tenant_id=t1.id,
                camera_id=cam1.id,
                alert_type="intrusion",
                severity="high",
                confidence=0.91,
                metadata_={"face_boxes": [[5, 5, 20, 20]]},
            )
            a2 = Alert(
                tenant_id=t1.id,
                camera_id=cam1.id,
                alert_type="person",
                severity="medium",
                confidence=0.85,
            )
            a_other = Alert(
                tenant_id=t2.id,
                camera_id=cam2.id,
                alert_type="intrusion",
                severity="critical",
                confidence=0.99,
            )
            session.add_all([a1, a2, a_other])
            await session.flush()

            session.add_all(
                [
                    AlertClip(
                        alert_id=a1.id,
                        file_path=str(video_path),
                        thumbnail_path=str(symlink_path),
                        duration_s=2.0,
                        size_bytes=video_path.stat().st_size,
                        recording_status="ready",
                    ),
                    AlertClip(
                        alert_id=a2.id,
                        file_path=str(corrupt_path),
                        thumbnail_path=str(enc_snap),
                        duration_s=1.0,
                        size_bytes=enc_snap.stat().st_size,
                        recording_status="ready",
                    ),
                    AlertClip(
                        alert_id=a_other.id,
                        file_path=str(t2_snap),
                        thumbnail_path=str(t2_snap),
                        duration_s=1.0,
                        size_bytes=t2_snap.stat().st_size,
                        recording_status="ready",
                    ),
                ]
            )

            # Incident references both join table alerts AND attempts legacy cross-tenant alert_id
            inc = Incident(
                tenant_id=t1.id,
                title="Retained media review",
                alert_ids=[a1.id, a2.id, a_other.id],
                camera_ids=[cam1.id],
            )
            session.add(inc)
            await session.flush()
            session.add_all(
                [
                    IncidentAlert(incident_id=inc.id, alert_id=a1.id),
                    IncidentAlert(incident_id=inc.id, alert_id=a2.id),
                ]
            )
            await session.commit()

            # Cross-tenant caller fails closed immediately
            with pytest.raises(PermissionError):
                await load_incident_retained_frames(
                    session, inc, tenant_id=t2.id, max_frames=4, config=cfg
                )

            frames = await load_incident_retained_frames(
                session, inc, tenant_id=t1.id, max_frames=4, config=cfg
            )
            # 2 keyframes from a1 video + 1 decrypted snapshot from a2 = 3 frames (<=4)
            assert len(frames) == 3
            assert all(f.alert_id in {a1.id, a2.id} for f in frames)
            assert all(str(t2_snap) not in f.source_path for f in frames)
            assert all(str(outside_file) not in f.source_path for f in frames)
            a1_frames = [f for f in frames if f.alert_id == a1.id]
            assert len(a1_frames) == 2
            assert a1_frames[0].face_boxes == [(5, 5, 20, 20)]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_incident_vlm_triage_endpoint_roundtrip(authed_client, viewer_client):
    viewer, _other = viewer_client
    inc = await authed_client.post(
        "/api/incidents",
        json={"title": "Gate perimeter review", "description": "Check loading bay event", "alert_ids": []},
    )
    assert inc.status_code == 201
    inc_id = inc.json()["id"]

    # Viewer cannot trigger triage
    denied = await viewer.post(f"/api/incidents/{inc_id}/vlm-triage")
    assert denied.status_code == 403

    # First call: no retained frames -> unavailable, frames_evaluated == 0, NOT cached
    res1 = await authed_client.post(f"/api/incidents/{inc_id}/vlm-triage")
    assert res1.status_code == 200
    body1 = res1.json()
    assert body1["incident_id"] == inc_id
    assert body1["cached"] is False
    assert body1["triage"]["status"] == "unavailable"
    assert body1["triage"]["frames_evaluated"] == 0

    # Incident detail must still have vlm_summary == None (never persisted unavailable!)
    detail = await authed_client.get(f"/api/incidents/{inc_id}")
    assert detail.status_code == 200
    assert detail.json()["vlm_summary"] is None

    # Second call must ALSO not return cached=True
    res2 = await authed_client.post(f"/api/incidents/{inc_id}/vlm-triage")
    assert res2.status_code == 200
    body2 = res2.json()
    assert body2["cached"] is False
    assert body2["triage"]["status"] == "unavailable"
    assert body2["triage"]["frames_evaluated"] == 0


@pytest.mark.asyncio
async def test_incident_vlm_triage_real_loopback_http_dispatch_and_caching(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from tests.conftest import _make_client, _seed_alerts, _seed_base, _setup_db

    received_requests: list[dict[str, Any]] = []
    server_mode = {"status": 200}

    def _handle_vlm(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        received_requests.append(payload)
        if server_mode["status"] != 200:
            return server_mode["status"], {"error": "sidecar_failure"}
        return 200, {
            "summary": "Two people carrying a violent crate near north bay.",
            "severity_hint": "high",
            "model_id": "qwen2-vl-local-7b",
        }

    server, thread, endpoint_url = _start_loopback_vlm_server(_handle_vlm)
    engine = await _setup_db()
    reset_default_vram_ledger(VRAMLedger(total_memory_mb=16384, device_index=0))

    try:
        tenant, _user, camera = await _seed_base(engine)
        alerts = await _seed_alerts(engine, tenant.id, camera.id, count=2)

        clips_dir = tmp_path / "clips"
        snap1 = clips_dir / str(tenant.id) / "snap1.jpg"
        snap2 = clips_dir / str(tenant.id) / "snap2.jpg"
        _write_test_jpeg(snap1, (220, 210, 200))
        _write_test_jpeg(snap2, (190, 180, 170))

        async for session in get_session(engine):
            a0 = await session.get(Alert, alerts[0].id)
            assert a0 is not None
            a0.metadata_ = {"face_boxes": [[10, 10, 30, 30]]}
            session.add_all(
                [
                    AlertClip(
                        alert_id=alerts[0].id,
                        file_path=str(snap1),
                        thumbnail_path=str(snap1),
                        duration_s=1.0,
                        size_bytes=snap1.stat().st_size,
                        recording_status="ready",
                    ),
                    AlertClip(
                        alert_id=alerts[1].id,
                        file_path=str(snap2),
                        thumbnail_path=str(snap2),
                        duration_s=1.0,
                        size_bytes=snap2.stat().st_size,
                        recording_status="ready",
                    ),
                ]
            )
            await session.commit()

        cfg = SentinelConfig(
            environment="test",
            vlm=VLMConfig(
                enabled=True,
                local_endpoint=endpoint_url,
                model_id="local-vlm",
                max_frames=4,
                timeout_s=5.0,
                vram_budget_mb=2048,
            ),
        )
        cfg.storage.clips_dir = str(clips_dir)
        monkeypatch.setattr(incidents_mod, "load_config", lambda: cfg)

        client = await _make_client(engine)
        try:
            create_resp = await client.post(
                "/api/incidents",
                json={"title": "North bay review", "alert_ids": [alerts[0].id, alerts[1].id]},
            )
            assert create_resp.status_code == 201
            inc_id = create_resp.json()["id"]

            # Seed a legacy cached `unavailable` row to prove it is ignored and re-evaluated
            async for session in get_session(engine):
                inc_row = await session.get(Incident, inc_id)
                assert inc_row is not None
                inc_row.vlm_summary_json = json.dumps(
                    {"status": "unavailable", "reason": "no_frames", "incident_id": inc_id}
                )
                await session.commit()

            # 1. Sidecar returns HTTP 500 -> status=failed, frames_evaluated=0, NOT cached
            server_mode["status"] = 500
            failed_resp = await client.post(f"/api/incidents/{inc_id}/vlm-triage")
            assert failed_resp.status_code == 200
            failed_body = failed_resp.json()
            assert failed_body["cached"] is False
            assert failed_body["triage"]["status"] == "failed"
            assert failed_body["triage"]["frames_evaluated"] == 0

            # 2. Sidecar returns HTTP 200 -> loads both retained snapshots, face-masks frame 0,
            #    redacts banned words, records exact frames_evaluated == 2, and caches result
            server_mode["status"] = 200
            ok_resp = await client.post(f"/api/incidents/{inc_id}/vlm-triage")
            assert ok_resp.status_code == 200
            ok_body = ok_resp.json()
            assert ok_body["cached"] is False
            triage = ok_body["triage"]
            assert triage["status"] == "completed"
            assert triage["frames_evaluated"] == 2
            assert triage["model_id"] == "qwen2-vl-local-7b"
            assert triage["anonymized_faces"] is True
            assert "violent" not in triage["summary"].lower()

            # Verify real HTTP payload carried 2 JPEG images and face box on frame 0 was zeroed
            last_req = received_requests[-1]
            assert last_req["frame_count"] == 2
            assert len(last_req["images_b64"]) == 2
            decoded_0 = cv2.imdecode(
                np.frombuffer(base64.b64decode(last_req["images_b64"][0]), dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            assert decoded_0 is not None
            # Center of [10, 10, 30, 30] masked region must be dark (near zero after JPEG)
            assert float(decoded_0[15:25, 15:25].mean()) < 10.0
            # Unmasked corner remains bright
            assert float(decoded_0[0:8, 0:8].mean()) > 150.0

            # 3. Subsequent call returns cached=True without hitting sidecar again
            req_count_before = len(received_requests)
            cached_resp = await client.post(f"/api/incidents/{inc_id}/vlm-triage")
            assert cached_resp.status_code == 200
            cached_body = cached_resp.json()
            assert cached_body["cached"] is True
            assert cached_body["triage"]["status"] == "completed"
            assert cached_body["triage"]["frames_evaluated"] == 2
            assert len(received_requests) == req_count_before

            # 4. Verify DB persisted completed summary
            async for session in get_session(engine):
                row = (
                    await session.execute(select(Incident).where(Incident.id == inc_id))
                ).scalar_one()
                stored = json.loads(row.vlm_summary_json)
                assert stored["status"] == "completed"
                assert stored["frames_evaluated"] == 2
        finally:
            await client.aclose()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        reset_default_vram_ledger(None)
        app.dependency_overrides.pop(get_db_session, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_incident_vlm_triage_cross_tenant_returns_404(tmp_path):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from tests.conftest import _make_client, _setup_db

    engine = await _setup_db()
    try:
        async for session in get_session(engine):
            t_a = Tenant(name="Alpha", slug="alpha")
            t_b = Tenant(name="Beta", slug="beta")
            session.add_all([t_a, t_b])
            await session.flush()
            u_a = User(
                tenant_id=t_a.id,
                email="alpha@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            u_b = User(
                tenant_id=t_b.id,
                email="beta@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            cam_a = Camera(
                tenant_id=t_a.id,
                name="AlphaCam",
                source_type="usb",
                source_uri="/dev/video0",
            )
            session.add_all([u_a, u_b, cam_a])
            await session.flush()
            inc_a = Incident(tenant_id=t_a.id, title="Alpha Secret Incident")
            session.add(inc_a)
            await session.commit()
            inc_a_id = inc_a.id

        client_b = await _make_client(engine, email="beta@test.com")
        try:
            resp = await client_b.post(f"/api/incidents/{inc_a_id}/vlm-triage")
            assert resp.status_code == 404
        finally:
            await client_b.aclose()

        async for session in get_session(engine):
            inc_row = await session.get(Incident, inc_a_id)
            assert inc_row is not None
            assert inc_row.vlm_summary_json is None
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        await engine.dispose()


def test_edge_vlm_suspend_mode_fails_closed_without_coordinator_and_coordinates_redis_leases():
    import fakeredis

    from sentinel.gpu_runtime.vram_ledger import SENTINEL_GPU_RESERVATION_KEY

    called = {"n": 0}

    def _infer(img, prompt):
        called["n"] += 1
        return {"summary": "Person near gate.", "severity_hint": "low"}

    # Even with no vram_ledger, suspend_mode=True without gpu_coordinator MUST fail closed
    svc_no_coord = EdgeVLMTriageService(
        vram_ledger=None,
        gpu_coordinator=None,
        inference_fn=_infer,
    )
    res = svc_no_coord.triage_incident(
        incident_id=91,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
    )
    assert res["status"] == "skipped_vram_exclusive"
    assert res["reason"] == "gpu_coordinator_required_for_suspend"
    assert res["frames_evaluated"] == 0
    assert called["n"] == 0

    # With fakeredis coordinator, Redis leases are cleared during exclusive run and restored after
    r = fakeredis.FakeRedis()
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    coord = GPUWorkerCoordinator(r, gpu_uuid="gpu-0")
    key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid="gpu-0")
    field = f"{SLOT_YOLO_PYTORCH}|ultralytics_yolo"
    assert int(r.hget(key, field)) == 2048

    observed_during_vlm: dict[str, Any] = {}

    def _infer_inspect(img, prompt):
        observed_during_vlm["redis_lease_during"] = r.hget(key, field)
        observed_during_vlm["slot_mb_during"] = ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb
        return {"summary": "Delivery van parked.", "severity_hint": "info"}

    svc = EdgeVLMTriageService(
        vram_ledger=ledger,
        gpu_coordinator=coord,
        vram_budget_mb=2048,
        inference_fn=_infer_inspect,
    )
    ok = svc.triage_incident(
        incident_id=92,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
    )
    assert ok["status"] == "completed"
    assert ok["frames_evaluated"] == 1
    assert observed_during_vlm["redis_lease_during"] is None
    assert observed_during_vlm["slot_mb_during"] == 0
    # Restored in both local ledger and Redis after exit
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 2048
    assert int(r.hget(key, field)) == 2048


@pytest.mark.asyncio
async def test_opencv_less_container_incident_frames_and_edge_vlm_safety(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.services import edge_vlm as edge_vlm_mod
    from sentinel.services import incident_frames as incident_frames_mod
    from sentinel.services.incident_frames import RawEncodedFrame

    clips_dir = tmp_path / "clips"
    cfg = SentinelConfig(environment="test")
    cfg.storage.clips_dir = str(clips_dir)

    snap_plain = clips_dir / "1" / "plain.jpg"
    snap_masked = clips_dir / "1" / "masked.jpg"
    video_path = clips_dir / "1" / "clip.avi"
    _write_test_jpeg(snap_plain, (200, 180, 160))
    _write_test_jpeg(snap_masked, (210, 190, 170))
    _write_test_video(video_path, frame_count=6)

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        async for session in get_session(engine):
            t1 = Tenant(name="T1", slug="t1")
            session.add(t1)
            await session.flush()
            cam1 = Camera(tenant_id=t1.id, name="C1", source_type="usb", source_uri="/dev/video0")
            session.add(cam1)
            await session.flush()

            a_video = Alert(
                tenant_id=t1.id,
                camera_id=cam1.id,
                alert_type="intrusion",
                severity="high",
                confidence=0.9,
            )
            a_plain = Alert(
                tenant_id=t1.id,
                camera_id=cam1.id,
                alert_type="person",
                severity="medium",
                confidence=0.85,
            )
            a_masked = Alert(
                tenant_id=t1.id,
                camera_id=cam1.id,
                alert_type="person",
                severity="medium",
                confidence=0.85,
                metadata_={"face_boxes": [[10, 10, 30, 30]]},
            )
            session.add_all([a_video, a_plain, a_masked])
            await session.flush()
            session.add_all(
                [
                    AlertClip(
                        alert_id=a_video.id,
                        file_path=str(video_path),
                        duration_s=1.2,
                        size_bytes=video_path.stat().st_size,
                        recording_status="ready",
                    ),
                    AlertClip(
                        alert_id=a_plain.id,
                        file_path=str(snap_plain),
                        thumbnail_path=str(snap_plain),
                        duration_s=1.0,
                        size_bytes=snap_plain.stat().st_size,
                        recording_status="ready",
                    ),
                    AlertClip(
                        alert_id=a_masked.id,
                        file_path=str(snap_masked),
                        thumbnail_path=str(snap_masked),
                        duration_s=1.0,
                        size_bytes=snap_masked.stat().st_size,
                        recording_status="ready",
                    ),
                ]
            )
            inc_video = Incident(tenant_id=t1.id, title="Video Only", alert_ids=[a_video.id])
            inc_plain = Incident(tenant_id=t1.id, title="Plain Image", alert_ids=[a_plain.id])
            inc_masked = Incident(tenant_id=t1.id, title="Masked Image", alert_ids=[a_masked.id])
            session.add_all([inc_video, inc_plain, inc_masked])
            await session.flush()
            session.add_all(
                [
                    IncidentAlert(incident_id=inc_video.id, alert_id=a_video.id),
                    IncidentAlert(incident_id=inc_plain.id, alert_id=a_plain.id),
                    IncidentAlert(incident_id=inc_masked.id, alert_id=a_masked.id),
                ]
            )
            await session.commit()

            # Simulate sentinel-core container: OpenCV absent in both modules
            monkeypatch.setattr(incident_frames_mod, "cv2", None)
            monkeypatch.setattr(edge_vlm_mod, "cv2", None)

            # 1. With ffmpeg available on PATH (sentinel-core image): image + video decode & HTTP encode succeed
            if incident_frames_mod.shutil.which("ffmpeg") is not None:
                vid_frames = await load_incident_retained_frames(
                    session, inc_video, tenant_id=t1.id, max_frames=2, config=cfg
                )
                assert len(vid_frames) == 2
                assert all(isinstance(f.frame_bgr, np.ndarray) for f in vid_frames)

                masked_frames = await load_incident_retained_frames(
                    session, inc_masked, tenant_id=t1.id, max_frames=2, config=cfg
                )
                assert len(masked_frames) == 1
                assert isinstance(masked_frames[0].frame_bgr, np.ndarray)

                captured_payloads: list[dict[str, Any]] = []

                def _mock_http(
                    req: httpx.Request, _out: list[dict[str, Any]] = captured_payloads
                ) -> httpx.Response:
                    _out.append(json.loads(req.content.decode("utf-8")))
                    return httpx.Response(
                        200,
                        json={"summary": "Vehicle entered bay.", "severity_hint": "low"},
                    )

                svc_ff = EdgeVLMTriageService(
                    local_endpoint="http://127.0.0.1:8090/v1/triage",
                    http_transport=httpx.MockTransport(_mock_http),
                )
                res_ff = svc_ff.triage_incident(incident_id=inc_masked.id, frames=masked_frames)
                assert res_ff["status"] == "completed"
                assert res_ff["frames_evaluated"] == 1
                assert res_ff["anonymized_faces"] is True
                assert len(captured_payloads[-1]["images_b64"]) == 1

            # 2. With BOTH cv2=None AND ffmpeg unavailable: zero AttributeError, clean degradation
            monkeypatch.setattr(incident_frames_mod.shutil, "which", lambda _name: None)
            monkeypatch.setattr(edge_vlm_mod.shutil, "which", lambda _name: None)

            # Video clip -> clean empty list with unavailable_reason="opencv_unavailable_in_container"
            vid_no_backend = await load_incident_retained_frames(
                session, inc_video, tenant_id=t1.id, max_frames=2, config=cfg
            )
            assert len(vid_no_backend) == 0
            assert vid_no_backend.unavailable_reason == "opencv_unavailable_in_container"

            # Masked image -> refuses unmasked passthrough, sets unavailable_reason
            masked_no_backend = await load_incident_retained_frames(
                session, inc_masked, tenant_id=t1.id, max_frames=2, config=cfg
            )
            assert len(masked_no_backend) == 0
            assert masked_no_backend.unavailable_reason == "opencv_unavailable_in_container"

            # Unmasked JPEG -> RawEncodedFrame passthrough works over local HTTP without cv2/ffmpeg
            plain_no_backend = await load_incident_retained_frames(
                session, inc_plain, tenant_id=t1.id, max_frames=2, config=cfg
            )
            assert len(plain_no_backend) == 1
            assert isinstance(plain_no_backend[0], RawEncodedFrame)

            passthrough_transport = httpx.MockTransport(
                lambda _req: httpx.Response(
                    200, json={"summary": "Door remained closed.", "severity_hint": "info"}
                )
            )
            svc_no_cv = EdgeVLMTriageService(
                local_endpoint="http://127.0.0.1:8090/v1/triage",
                http_transport=passthrough_transport,
            )
            res_raw = svc_no_cv.triage_incident(incident_id=inc_plain.id, frames=plain_no_backend)
            assert res_raw["status"] == "completed"
            assert res_raw["frames_evaluated"] == 1

            # RawEncodedFrame WITH caller-supplied face_boxes fails closed (never leaks unmasked face)
            res_raw_masked = svc_no_cv.triage_incident(
                incident_id=inc_plain.id,
                frames=plain_no_backend,
                face_boxes=[(5, 5, 20, 20)],
            )
            assert res_raw_masked["status"] == "failed"
            assert res_raw_masked["reason"] == "opencv_unavailable_for_frame_encoding"
            assert res_raw_masked["frames_evaluated"] == 0

            # Numpy array frames with cv2=None and no ffmpeg -> fails cleanly, no AttributeError
            res_np = svc_no_cv.triage_incident(
                incident_id=99,
                frames=[np.full((32, 32, 3), 120, dtype=np.uint8)],
            )
            assert res_np["status"] == "failed"
            assert res_np["reason"] == "opencv_unavailable_for_frame_encoding"
            assert res_np["frames_evaluated"] == 0

            # Empty list carrying unavailable_reason surfaces it cleanly
            res_unavail = svc_no_cv.triage_incident(incident_id=inc_video.id, frames=vid_no_backend)
            assert res_unavail["status"] == "unavailable"
            assert res_unavail["reason"] == "opencv_unavailable_in_container"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_incident_vlm_triage_api_wires_redis_coordinator_and_host_vram_ledger(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    import fakeredis

    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from tests.conftest import _make_client, _seed_alerts, _seed_base, _setup_db

    fake_r = fakeredis.FakeRedis()

    class _KeepOpenRedisProxy:
        def __init__(self, inner):
            self._inner = inner

        def close(self) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    # Simulate an 8 GB host GPU with active YOLO reservation published to Redis
    host_ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    host_ledger.coordinate_redis_slot(fake_r, SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    host_ledger.publish(fake_r)

    host_coord = GPUWorkerCoordinator(fake_r, gpu_uuid="gpu-0")
    host_coord.register_worker("inference-1", role="inference", pid=9999, ttl_s=60.0)

    def _handle_vlm(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {
            "summary": "Person walked across courtyard.",
            "severity_hint": "low",
            "model_id": "qwen2-vl-local",
        }

    server, thread, endpoint_url = _start_loopback_vlm_server(_handle_vlm)
    engine = await _setup_db()
    # Intentionally set API process local ledger to 16 GB to prove Redis 8 GB host ledger takes precedence!
    reset_default_vram_ledger(VRAMLedger(total_memory_mb=16384, device_index=0))

    try:
        tenant, _user, camera = await _seed_base(engine)
        alerts = await _seed_alerts(engine, tenant.id, camera.id, count=1)

        clips_dir = tmp_path / "clips"
        snap = clips_dir / str(tenant.id) / "snap.jpg"
        _write_test_jpeg(snap, (180, 170, 160))

        async for session in get_session(engine):
            session.add(
                AlertClip(
                    alert_id=alerts[0].id,
                    file_path=str(snap),
                    thumbnail_path=str(snap),
                    duration_s=1.0,
                    size_bytes=snap.stat().st_size,
                    recording_status="ready",
                )
            )
            await session.commit()

        cfg = SentinelConfig(
            environment="test",
            vlm=VLMConfig(
                enabled=True,
                local_endpoint=endpoint_url,
                model_id="qwen2-vl-local",
                max_frames=2,
                timeout_s=5.0,
                vram_budget_mb=2048,
            ),
        )
        cfg.storage.clips_dir = str(clips_dir)
        monkeypatch.setattr(incidents_mod, "load_config", lambda: cfg)
        monkeypatch.setattr(incidents_mod, "_connect_vlm_redis", lambda _c: _KeepOpenRedisProxy(fake_r))

        client = await _make_client(engine)
        try:
            create_resp = await client.post(
                "/api/incidents",
                json={"title": "8GB host coordination test", "alert_ids": [alerts[0].id]},
            )
            assert create_resp.status_code == 201
            inc_id = create_resp.json()["id"]

            # 1. suspend_mode=False respects 8 GB host budget from Redis and refuses co-residency
            res_co = await client.post(f"/api/incidents/{inc_id}/vlm-triage")
            assert res_co.status_code == 200
            assert res_co.json()["triage"]["status"] == "skipped_vram_exclusive"
            assert res_co.json()["triage"]["frames_evaluated"] == 0

            # 2. suspend_mode=True pauses live worker via Redis coordinator and succeeds when worker ACKs
            stop_ack = threading.Event()

            def _worker_ack_loop() -> None:
                wc = GPUWorkerCoordinator(fake_r, gpu_uuid="gpu-0")
                while not stop_ack.is_set():
                    wc.ack_pause_if_requested("inference-1")
                    stop_ack.wait(0.01)

            ack_thread = threading.Thread(target=_worker_ack_loop, daemon=True)
            ack_thread.start()
            try:
                res_susp = await client.post(
                    f"/api/incidents/{inc_id}/vlm-triage",
                    params={"suspend_mode": "true"},
                )
                assert res_susp.status_code == 200
                triage = res_susp.json()["triage"]
                assert triage["status"] == "completed"
                assert triage["frames_evaluated"] == 1
                assert triage["vram_exclusive"] is True
                assert host_coord.active_pause_request() is None
            finally:
                stop_ack.set()
                ack_thread.join(timeout=2.0)
        finally:
            await client.aclose()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        reset_default_vram_ledger(None)
        app.dependency_overrides.pop(get_db_session, None)
        await engine.dispose()
