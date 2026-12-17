"""Sentinel 4.0 Task 4 tests (F4.02): NVENC WHEP gateway, MediaMTX auth, SEI PTS sync, and WS fallback."""

from __future__ import annotations

import fakeredis
import pytest

from sentinel.api import stream
from sentinel.config import StreamingConfig
from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger
from sentinel.inference.live_nvenc import (
    LiveNVENCStreamer,
    build_sei_pts_uuid_nal,
    detect_nvenc_capability,
    extract_sei_pts_uuid,
)


def test_sei_pts_uuid_roundtrip_and_ebsp_safety():
    nal = build_sei_pts_uuid_nal(camera_id=7, seq=0x00000102, monotonic_pts_ns=1_700_000_000_123_456_789)
    assert nal.startswith(b"\x00\x00\x00\x01\x06")
    # Body after startcode + nal header + payloadType(0x05) must not contain unescaped start-codes
    assert b"\x00\x00\x00\x01" not in nal[4:]
    parsed = extract_sei_pts_uuid(nal)
    assert parsed == (7, 0x00000102, 1_700_000_000_123_456_789)


def test_nvenc_streamer_demand_gated_and_vram_bounded(monkeypatch):
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    sent_commands: list[list[str]] = []

    class _FakeProc:
        def __init__(self, cmd):
            sent_commands.append(list(cmd))
            self.stdin_writes = []
            self.returncode = None

        @property
        def stdin(self):
            class _W:
                def __init__(self, outer):
                    self.outer = outer

                def write(self, data):
                    self.outer.stdin_writes.append(data)

                def flush(self):
                    pass

                def close(self):
                    pass

            return _W(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    caps = detect_nvenc_capability()
    assert caps.encoder_name in {"h264_nvenc", "nvv4l2h264enc", "libx264", "none"}

    streamer = LiveNVENCStreamer(
        camera_id=2,
        rtsp_publish_url="rtsp://127.0.0.1:8554/cam_2",
        width=640,
        height=360,
        fps=15,
        vram_ledger=ledger,
        vram_budget_mb=48,
        process_factory=_FakeProc,
        encoder_override="h264_nvenc",
    )
    # Idle (has_demand=False): quiet, zero process spawned, zero VRAM reserved
    assert streamer.push_annexb_or_frame(b"dummy", seq=1, monotonic_pts_ns=100, has_demand=False) is False
    assert sent_commands == []
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0

    # Active viewer demand: reserves slot cleanly and builds h264_nvenc command
    assert streamer.push_annexb_or_frame(b"\x00" * (640 * 360 * 3), seq=2, monotonic_pts_ns=200, has_demand=True) is True
    assert len(sent_commands) == 1
    assert "h264_nvenc" in sent_commands[0]
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 48

    streamer.close()
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0


def test_streaming_config_whep_flags_default_disabled():
    cfg = StreamingConfig()
    assert cfg.whep_enabled is False
    assert cfg.live_nvenc_enabled is False


@pytest.fixture
def main_redis(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=server))
    stream.local_tickets.clear()
    return fakeredis.FakeRedis(server=server)


@pytest.mark.asyncio
async def test_mediamtx_auth_hook_validates_whep_ticket(authed_client, main_redis):
    res = await authed_client.post("/api/stream/ticket", json={"camera_id": 1, "purpose": "whep"})
    assert res.status_code == 200
    ticket = res.json()["ticket"]

    # Valid WHEP reader for cam_1 passes
    ok = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={"path": "cam_1", "action": "read", "protocol": "whep", "query": f"ticket={ticket}", "ip": "172.28.0.10"},
    )
    assert ok.status_code == 200

    # Single-use ticket replay is refused
    replay = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={"path": "cam_1", "action": "read", "protocol": "whep", "query": f"ticket={ticket}", "ip": "172.28.0.10"},
    )
    assert replay.status_code == 401

    # Fresh ticket presented for wrong camera path is rejected
    t2 = (await authed_client.post("/api/stream/ticket", json={"camera_id": 1, "purpose": "whep"})).json()["ticket"]
    wrong_cam = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={"path": "cam_2", "action": "read", "protocol": "whep", "query": f"ticket={t2}", "ip": "172.28.0.10"},
    )
    assert wrong_cam.status_code == 403

    # Publish from external non-loopback IP is rejected
    ext_pub = await authed_client.post(
        "/api/internal/mediamtx/auth",
        json={"path": "cam_1", "action": "publish", "protocol": "rtsp", "query": "", "ip": "203.0.113.5"},
    )
    assert ext_pub.status_code == 403
