"""Rank 26 contract tests: MediaMTX/Nginx/Compose WHEP transport, publish auth & LiveEncoderManager."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import sys

import fakeredis
import fakeredis.aioredis
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import audit_deployment_surface as surface_audit  # noqa: E402
from scripts import run_all_pipelines  # noqa: E402
from sentinel.api import stream  # noqa: E402
from sentinel.config import SentinelConfig, StreamingConfig  # noqa: E402
from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger  # noqa: E402
from sentinel.inference.gpu import STATUS_KEY, publish_status, read_status  # noqa: E402
from sentinel.inference.live import LiveDemand  # noqa: E402
from sentinel.inference.live_nvenc import (  # noqa: E402
    LiveEncoderManager,
    LiveNVENCStreamer,
    NVENCCapability,
    build_rtsp_publish_url,
    build_sei_pts_uuid_nal,
    extract_sei_pts_uuid,
)
from sentinel.utils.transient_redis import live_demand_key, whep_demand_key  # noqa: E402


# ── 1. MediaMTX, Nginx & Docker Compose Transport Contracts ───────────────────


def test_mediamtx_config_binds_internal_rtsp_and_webrtc_ice_ports():
    cfg_path = ROOT / "nginx" / "mediamtx.yml"
    raw_text = cfg_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)

    assert data["rtsp"] is True
    assert data["rtspAddress"] == ":8554"
    assert "127.0.0.1:8554" not in raw_text
    assert data["webrtc"] is True
    assert data["webrtcAddress"] == ":8889"
    assert data["webrtcLocalUDPAddress"] == ":8189"
    assert data["webrtcLocalTCPAddress"] == ":8189"
    assert "webrtcAdditionalHosts" in data
    assert "MTX_WEBRTCADDITIONALHOSTS" in raw_text
    assert data["authMethod"] == "http"
    assert data["authHTTPAddress"] == "http://api:8000/api/internal/mediamtx/auth"


def test_compose_mediamtx_ice_ports_and_deployment_surface_audit():
    compose_raw = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    mediamtx = compose_raw["services"]["mediamtx"]

    assert "whep" in (mediamtx.get("profiles") or [])
    ports = [str(p) for p in (mediamtx.get("ports") or [])]
    assert any("8189/udp" in p and "SENTINEL_WEBRTC_UDP_PORT" in p for p in ports), ports
    assert any("8189/tcp" in p and "SENTINEL_WEBRTC_TCP_PORT" in p for p in ports), ports

    mtx_env = mediamtx.get("environment") or {}
    assert "MTX_WEBRTCADDITIONALHOSTS" in mtx_env
    assert "SENTINEL_WEBRTC_ADDITIONAL_HOSTS" in str(mtx_env["MTX_WEBRTCADDITIONALHOSTS"])

    # Shared publish secret env/file wiring on api & inference (no hardcoded secrets)
    for svc_name in ("api", "inference"):
        svc_env = compose_raw["services"][svc_name]["environment"]
        assert "SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET_FILE" in svc_env
        assert "SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET" in svc_env

    # Full 4-target deployment surface audit must pass with 0 errors and 0 warnings
    report = surface_audit.audit_all_targets(ROOT, use_docker=False)
    assert report["ok"] is True, json.dumps(report, indent=2)
    assert report["summary"]["total_targets"] == 4
    assert report["summary"]["passed_targets"] == 4
    assert report["summary"]["error_count"] == 0
    assert report["summary"]["warning_count"] == 0

    # Removing the `whep` profile while keeping port 8189 must be flagged by the auditor
    rendered, _ = surface_audit.load_compose_target(
        ROOT, surface_audit.SUPPORTED_TARGETS["default"], use_docker=False
    )
    mutated = copy.deepcopy(rendered)
    mutated["services"]["mediamtx"]["profiles"] = []
    findings = surface_audit.audit_compose_config("synthetic-unprofiled", mutated)
    assert any(
        f.service == "mediamtx" and f.rule == "published_ports" for f in findings
    )


def test_nginx_whep_proxy_preserves_rfc9725_methods_and_headers():
    conf = (ROOT / "nginx" / "sentinel.conf").read_text(encoding="utf-8")
    match = re.search(r"location\s+/whep/\s*\{(?P<body>.*?)\n    \}", conf, re.DOTALL)
    assert match is not None, "Missing location /whep/ block in nginx/sentinel.conf"
    body = match.group("body")

    assert "http://mediamtx:8889" in body
    assert "proxy_pass $mediamtx_upstream;" in body
    for method in ("POST", "PATCH", "DELETE", "OPTIONS"):
        assert method in body, f"Expected HTTP method {method} in /whep/ block"
    assert "proxy_redirect http://mediamtx:8889/ /whep/;" in body
    assert "proxy_pass_header Location;" in body
    assert "proxy_pass_header ETag;" in body
    assert "proxy_buffering off;" in body


# ── 2. Hardened MediaMTX Publish Auth & Single-Use WHEP Read Tickets ─────────


@pytest.fixture
def whep_redis(monkeypatch):
    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(
        stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server)
    )
    monkeypatch.setattr(
        stream,
        "get_transient_redis_async",
        lambda **_kw: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    stream.local_tickets.clear()
    return {
        "main": fakeredis.FakeRedis(server=main_server),
        "transient": fakeredis.FakeRedis(server=transient_server),
    }


@pytest.mark.asyncio
async def test_mediamtx_publish_auth_requires_shared_secret_and_internal_ip(
    authed_client, whep_redis, monkeypatch, tmp_path: Path
):
    # Clear any ambient publish secret env vars
    for key in (
        "SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET",
        "SENTINEL_STREAMING_MEDIAMTX_PUBLISH_SECRET",
        "SENTINEL_MEDIAMTX_PUBLISH_SECRET",
        "SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET_FILE",
        "SENTINEL_MEDIAMTX_PUBLISH_SECRET_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    # 1. No publish secret configured -> fail closed even for RFC1918 & loopback IPs
    for ip in ("127.0.0.1", "172.28.0.5", "10.0.0.2", "192.168.1.20"):
        res = await authed_client.post(
            "/api/internal/mediamtx/auth",
            json={"path": "cam_1", "action": "publish", "protocol": "rtsp", "query": "", "ip": ip},
        )
        assert res.status_code == 403, f"Unauthenticated RFC1918 publish from {ip} must be rejected"

    # 2. Configure publish secret via secret file
    secret_value = "mtx-pub-secret-9f8e7d6c5b4a3210"
    secret_file = tmp_path / "mediamtx-publish.secret"
    secret_file.write_text(f"{secret_value}\n", encoding="utf-8")
    monkeypatch.setenv("SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET_FILE", str(secret_file))

    # Missing secret -> 401
    missing = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={"path": "cam_1", "action": "publish", "protocol": "rtsp", "query": "", "ip": "172.28.0.5"},
    )
    assert missing.status_code == 401

    # Wrong secret -> 403
    wrong = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "publish",
            "protocol": "rtsp",
            "password": "wrong-secret",
            "query": "",
            "ip": "172.28.0.5",
        },
    )
    assert wrong.status_code == 403

    # External IP even WITH valid secret -> 403
    external = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "publish",
            "protocol": "rtsp",
            "password": secret_value,
            "query": "",
            "ip": "198.51.100.42",
        },
    )
    assert external.status_code == 403

    # Invalid stream path even with valid secret + internal IP -> 403
    bad_path = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "admin_stream",
            "action": "publish",
            "protocol": "rtsp",
            "password": secret_value,
            "query": "",
            "ip": "172.28.0.5",
        },
    )
    assert bad_path.status_code == 403

    # Valid secret via password + internal Docker IP -> 200
    ok_pw = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "publish",
            "protocol": "rtsp",
            "user": "sentinel",
            "password": secret_value,
            "query": "",
            "ip": "172.28.0.5",
        },
    )
    assert ok_pw.status_code == 200
    assert ok_pw.json() == {"authorized": True}

    # Valid secret via query token + internal IP -> 200
    ok_query = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "publish",
            "protocol": "rtsp",
            "query": f"token={secret_value}",
            "ip": "172.28.0.5",
        },
    )
    assert ok_query.status_code == 200
    assert ok_query.json() == {"authorized": True}


@pytest.mark.asyncio
async def test_mediamtx_whep_read_single_use_db_revalidated_and_sets_demand(
    authed_client, whep_redis
):
    res = await authed_client.post(
        "/api/stream/ticket", json={"camera_id": 1, "purpose": "whep"}
    )
    assert res.status_code == 200
    ticket = res.json()["ticket"]

    first = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "read",
            "protocol": "whep",
            "query": f"ticket={ticket}",
            "ip": "172.28.0.10",
        },
    )
    assert first.status_code == 200
    assert whep_redis["transient"].get(whep_demand_key(1)) == b"1"

    # Single-use replay rejected
    replay = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_1",
            "action": "read",
            "protocol": "whep",
            "query": f"ticket={ticket}",
            "ip": "172.28.0.10",
        },
    )
    assert replay.status_code == 401

    # Non-existent camera fails DB revalidation with 404
    bad_cam_ticket = stream.issue_ticket(
        {
            "user_id": 1,
            "tenant_id": 1,
            "camera_id": 9999,
            "purpose": "whep",
            "role": "owner",
            "token_version": 1,
        }
    )
    missing_cam = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={
            "path": "cam_9999",
            "action": "read",
            "protocol": "whep",
            "query": f"ticket={bad_cam_ticket}",
            "ip": "172.28.0.10",
        },
    )
    assert missing_cam.status_code == 404


# ── 3. LiveEncoderManager Demand-Gated Lifecycle & Honest SEI Status ─────────


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeProc:
    def __init__(self, cmd: list[str], *, fail_write: bool = False) -> None:
        self.cmd = list(cmd)
        self.fail_write = fail_write
        self.writes: list[bytes] = []
        self.returncode: int | None = None
        self.terminated = False

    @property
    def stdin(self):
        outer = self

        class _Stdin:
            def write(self, data: bytes) -> None:
                if outer.fail_write:
                    raise BrokenPipeError("pipe closed")
                outer.writes.append(data)

            def flush(self) -> None:
                pass

            def close(self) -> None:
                pass

        return _Stdin()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None) -> int:
        return 0


def test_live_encoder_manager_demand_gated_idle_teardown_and_honest_sei():
    clock = _FakeClock()
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    spawned: list[_FakeProc] = []

    def _make_streamer(**kwargs):
        return LiveNVENCStreamer(
            **kwargs,
            process_factory=lambda cmd: spawned.append(_FakeProc(cmd)) or spawned[-1],
            encoder_override="h264_nvenc",
        )

    manager = LiveEncoderManager(
        vram_ledger=ledger,
        rtsp_base_url="rtsp://mediamtx:8554",
        publish_secret="s3cr3t+pub/key",
        idle_stop_s=30.0,
        vram_budget_mb_per_camera=48,
        streamer_factory=_make_streamer,
        clock=clock,
        capability=NVENCCapability(available=True, encoder_name="h264_nvenc", is_jetson=False),
    )

    # Idle: zero processes spawned, zero VRAM allocated
    assert manager.ensure_streaming(1, 640, 360, 15, has_demand=False) is None
    assert spawned == []
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0

    # Active demand starts encoder, embeds publish secret in RTSP URL, reserves SLOT_MEDIA_CODECS
    frame_bytes = b"\x01" * (640 * 360 * 3)
    assert (
        manager.push_frame(
            1,
            frame_bytes,
            width=640,
            height=360,
            fps=15,
            seq=10,
            monotonic_pts_ns=123_456_789,
            has_demand=True,
        )
        is True
    )
    assert len(spawned) == 1
    assert "rtsp://sentinel:s3cr3t%2Bpub%2Fkey@mediamtx:8554/cam_1" in spawned[0].cmd
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 48

    st = manager.status()
    assert st["active_cameras"] == [1]
    assert st["nvenc_available"] is True
    assert st["sei_embedded"] is False
    assert st["sei_sync_mode"] == "sideband_redis"
    assert st["total_frames_pushed"] == 1
    assert st["cameras"]["1"]["sei_embedded"] is False
    assert st["cameras"]["1"]["sei_sync_mode"] == "sideband_redis"

    # Demand drops, but within idle_stop_s grace window (15s < 30s) -> still held warm
    clock.advance(15.0)
    assert manager.ensure_streaming(1, 640, 360, 15, has_demand=False) is None
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 48

    # Past idle_stop_s (31s total) -> cleanly stopped & SLOT_MEDIA_CODECS released
    clock.advance(16.0)
    assert manager.ensure_streaming(1, 640, 360, 15, has_demand=False) is None
    assert spawned[0].terminated is True
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
    assert manager.status()["active_cameras"] == []
    assert manager.status()["total_frames_pushed"] == 1


def test_live_encoder_manager_releases_vram_on_spawn_error_write_error_and_stop_all():
    clock = _FakeClock()
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)

    # 1. Subprocess spawn raises -> SLOT_MEDIA_CODECS MUST be released cleanly
    def _boom_factory(**kwargs):
        def _fail_proc(_cmd):
            raise OSError("ffmpeg binary missing")

        return LiveNVENCStreamer(**kwargs, process_factory=_fail_proc, encoder_override="h264_nvenc")

    mgr_fail_start = LiveEncoderManager(
        vram_ledger=ledger,
        streamer_factory=_boom_factory,
        clock=clock,
    )
    assert mgr_fail_start.ensure_streaming(1, 640, 360, 15, has_demand=True) is None
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
    assert mgr_fail_start.status()["start_errors"] == 1
    assert mgr_fail_start.status()["active_cameras"] == []

    # 2. Pipe write failure -> streamer closed & SLOT_MEDIA_CODECS released
    def _broken_pipe_factory(**kwargs):
        return LiveNVENCStreamer(
            **kwargs,
            process_factory=lambda cmd: _FakeProc(cmd, fail_write=True),
            encoder_override="h264_nvenc",
        )

    mgr_write_err = LiveEncoderManager(
        vram_ledger=ledger,
        streamer_factory=_broken_pipe_factory,
        clock=clock,
    )
    assert (
        mgr_write_err.push_frame(
            2,
            b"\x00" * 64,
            width=320,
            height=240,
            fps=15,
            seq=1,
            monotonic_pts_ns=10,
            has_demand=True,
        )
        is False
    )
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
    assert mgr_write_err.status()["active_cameras"] == []

    # 3. Multi-camera stop_camera & stop_all release all SLOT_MEDIA_CODECS slots
    procs: list[_FakeProc] = []
    mgr_multi = LiveEncoderManager(
        vram_ledger=ledger,
        vram_budget_mb_per_camera=48,
        streamer_factory=lambda **kw: LiveNVENCStreamer(
            **kw,
            process_factory=lambda cmd: procs.append(_FakeProc(cmd)) or procs[-1],
            encoder_override="h264_nvenc",
        ),
        clock=clock,
    )
    assert mgr_multi.ensure_streaming(3, 640, 360, 15, has_demand=True) is not None
    assert mgr_multi.ensure_streaming(4, 640, 360, 15, has_demand=True) is not None
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 96

    assert mgr_multi.stop_camera(3) is True
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 48
    assert mgr_multi.stop_all() == 1
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
    assert all(p.terminated for p in procs)


# ── 4. Runtime Wiring, Status Publishing & SEI PTS Round-Trip ────────────────


def test_run_all_pipelines_encoder_wiring_and_status_payload():
    cfg_disabled = SentinelConfig(
        streaming=StreamingConfig(whep_enabled=False, live_nvenc_enabled=True)
    )
    assert run_all_pipelines.build_live_encoder_manager(cfg_disabled) is None

    cfg_enabled = SentinelConfig(
        streaming=StreamingConfig(
            whep_enabled=True,
            live_nvenc_enabled=True,
            mediamtx_rtsp_url="rtsp://mediamtx:8554",
            mediamtx_publish_secret="runtime-secret",
        )
    )
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    mgr = run_all_pipelines.build_live_encoder_manager(cfg_enabled, vram_ledger=ledger)
    assert isinstance(mgr, LiveEncoderManager)
    assert build_rtsp_publish_url("rtsp://mediamtx:8554", 5, "runtime-secret") == (
        "rtsp://sentinel:runtime-secret@mediamtx:8554/cam_5"
    )
    assert "runtime-secret" not in repr(cfg_enabled.streaming)

    # publish_status persists whep_encoder cleanly into sentinel:inference:status
    fake_redis = fakeredis.FakeRedis()
    publish_status(fake_redis, "running", whep_encoder=mgr.status())
    parsed = read_status(fake_redis.get(STATUS_KEY))
    assert parsed is not None
    assert parsed["whep_encoder"]["enabled"] is True
    assert parsed["whep_encoder"]["sei_embedded"] is False
    assert parsed["whep_encoder"]["active_cameras"] == []

    # LiveDemand detects both whep_demand_key and live_demand_key
    t_server = fakeredis.FakeServer()
    t_client = fakeredis.FakeRedis(server=t_server)
    demand = LiveDemand(lambda: fakeredis.FakeRedis(server=t_server))
    demand.register(1)
    demand.register(2)
    t_client.set(whep_demand_key(1), b"1", ex=30)
    t_client.set(live_demand_key(2), b"1", ex=5)
    demand.poll_once()
    assert demand.whep_watched(1) is True
    assert demand.watched(1) is False
    assert demand.whep_watched(2) is True


@pytest.mark.parametrize(
    "camera_id,seq,pts_ns",
    [
        (1, 0, 0),
        (7, 0x00000102, 1_700_000_000_123_456_789),
        (42, 0x000003000001, 0x0000000100000002),
    ],
)
def test_sei_pts_uuid_nal_roundtrip_inside_annexb_stream(camera_id: int, seq: int, pts_ns: int):
    sei_nal = build_sei_pts_uuid_nal(camera_id=camera_id, seq=seq, monotonic_pts_ns=pts_ns)
    assert sei_nal.startswith(b"\x00\x00\x00\x01\x06")
    assert b"\x00\x00\x00\x01" not in sei_nal[4:]
    assert extract_sei_pts_uuid(sei_nal) == (camera_id, seq, pts_ns)

    # Embedded between SPS and IDR NALs in a realistic Annex-B access unit
    sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e"
    idr = b"\x00\x00\x01\x65\x88\x84\x21"
    combined = sps + sei_nal + idr
    assert extract_sei_pts_uuid(combined) == (camera_id, seq, pts_ns)
