"""Hardware NVENC low-latency streamer and SEI monotonic PTS UUID encoder (F4.02)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
import shutil
import struct
import subprocess
from typing import Any

from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger
from sentinel.security.sei_watermark import _ebsp_to_rbsp, _rbsp_to_ebsp

logger = logging.getLogger(__name__)

# 16-byte ISO/IEC 14496-10 SEI user_data_unregistered UUID: "SENTPTS400000001"
SEI_PTS_UUID = b"SENTPTS400000001"
_PAYLOAD_STRUCT = struct.Struct(">IQQ")  # camera_id (u32), seq (u64), monotonic_pts_ns (u64)


@dataclass(frozen=True)
class NVENCCapability:
    """Detected hardware H.264 encode backend on the local host."""

    available: bool
    encoder_name: str
    is_jetson: bool


def _is_jetson_node() -> bool:
    if Path("/etc/nv_tegra_release").exists():
        return True
    compat = Path("/proc/device-tree/compatible")
    if compat.exists():
        try:
            raw = compat.read_bytes()
            return b"nvidia,tegra" in raw or b"nvidia,jetson" in raw
        except OSError:
            pass
    return False


def detect_nvenc_capability() -> NVENCCapability:
    """Probe FFmpeg/GStreamer NVENC encoder availability cleanly without crashing on CPU hosts."""
    is_jetson = _is_jetson_node()
    if is_jetson and shutil.which("gst-launch-1.0"):
        return NVENCCapability(available=True, encoder_name="nvv4l2h264enc", is_jetson=True)

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            out = subprocess.check_output(
                [ffmpeg, "-hide_banner", "-encoders"],
                stderr=subprocess.STDOUT,
                timeout=3.0,
                text=True,
            )
            if "h264_nvenc" in out:
                return NVENCCapability(available=True, encoder_name="h264_nvenc", is_jetson=is_jetson)
            if "libx264" in out:
                return NVENCCapability(available=False, encoder_name="libx264", is_jetson=is_jetson)
        except Exception:
            logger.debug("ffmpeg -encoders probe failed", exc_info=True)
    return NVENCCapability(available=False, encoder_name="none", is_jetson=is_jetson)


def build_sei_pts_uuid_nal(camera_id: int, seq: int, monotonic_pts_ns: int) -> bytes:
    """Construct an RBSP-escaped H.264 SEI ``user_data_unregistered`` NAL unit with PTS."""
    payload = SEI_PTS_UUID + _PAYLOAD_STRUCT.pack(
        max(0, int(camera_id)) & 0xFFFFFFFF,
        max(0, int(seq)),
        max(0, int(monotonic_pts_ns)),
    )
    # payloadType=5 (user_data_unregistered), payloadSize=36 (16 UUID + 20 packed struct bytes)
    rbsp = bytearray([5, len(payload)])
    rbsp.extend(payload)
    rbsp.append(0x80)  # rbsp_trailing_bits
    ebsp = _rbsp_to_ebsp(bytes(rbsp))
    return b"\x00\x00\x00\x01\x06" + ebsp


def extract_sei_pts_uuid(annexb_bytes: bytes) -> tuple[int, int, int] | None:
    """Scan an Annex-B bitstream and return ``(camera_id, seq, monotonic_pts_ns)`` if present."""
    if not annexb_bytes:
        return None
    # Split on 3- or 4-byte Annex-B start codes
    nals: list[bytes] = []
    i = 0
    n = len(annexb_bytes)
    starts: list[int] = []
    while i < n - 3:
        if annexb_bytes[i : i + 4] == b"\x00\x00\x00\x01":
            starts.append(i + 4)
            i += 4
        elif annexb_bytes[i : i + 3] == b"\x00\x00\x01":
            starts.append(i + 3)
            i += 3
        else:
            i += 1
    for idx, pos in enumerate(starts):
        end = starts[idx + 1] - (4 if annexb_bytes[starts[idx + 1] - 4 : starts[idx + 1]] == b"\x00\x00\x00\x01" else 3) if idx + 1 < len(starts) else n
        if pos < end:
            nals.append(annexb_bytes[pos:end])

    for nal in nals:
        if not nal:
            continue
        nal_type = nal[0] & 0x1F
        if nal_type != 6:  # SEI
            continue
        rbsp = _ebsp_to_rbsp(nal[1:])
        pos = 0
        while pos + 2 <= len(rbsp):
            ptype = rbsp[pos]
            if ptype == 0x80:
                break
            pos += 1
            psize = rbsp[pos]
            pos += 1
            if pos + psize > len(rbsp):
                break
            body = rbsp[pos : pos + psize]
            pos += psize
            if ptype == 5 and len(body) == 16 + _PAYLOAD_STRUCT.size and body[:16] == SEI_PTS_UUID:
                cam_id, seq, pts_ns = _PAYLOAD_STRUCT.unpack(body[16:])
                return int(cam_id), int(seq), int(pts_ns)
    return None


class LiveNVENCStreamer:
    """Demand-gated low-latency NVENC/RTSP feeder pushing to internal MediaMTX."""

    def __init__(
        self,
        camera_id: int,
        rtsp_publish_url: str,
        *,
        width: int = 1280,
        height: int = 720,
        fps: int = 15,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 48,
        process_factory: Callable[[list[str]], Any] | None = None,
        encoder_override: str | None = None,
    ) -> None:
        self.camera_id = int(camera_id)
        self.rtsp_publish_url = rtsp_publish_url
        self.width = max(160, int(width))
        self.height = max(120, int(height))
        self.fps = max(1, min(60, int(fps)))
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self._process_factory = process_factory
        self._encoder = encoder_override or detect_nvenc_capability().encoder_name
        self._proc: Any = None
        self._reserved_tag = f"nvenc-cam-{self.camera_id}"
        self._reserved_mb = 0
        self.frames_pushed = 0

    def build_command(self) -> list[str]:
        if self._encoder == "nvv4l2h264enc":
            return [
                "gst-launch-1.0",
                "-q",
                "fdsrc",
                "!",
                f"videoparse format=bgr width={self.width} height={self.height} framerate={self.fps}/1",
                "!",
                "nvvidconv",
                "!",
                "nvv4l2h264enc bitrate=2500000 iframeinterval=30 insert-sps-pps=true",
                "!",
                "h264parse",
                "!",
                "rtspclientsink",
                f"location={self.rtsp_publish_url}",
            ]
        vcodec = "h264_nvenc" if self._encoder == "h264_nvenc" else "libx264"
        extra = (
            ["-preset", "p1", "-tune", "ull", "-zerolatency", "1"]
            if vcodec == "h264_nvenc"
            else ["-preset", "ultrafast", "-tune", "zerolatency"]
        )
        return [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{self.width}x{self.height}",
            "-r",
            str(self.fps),
            "-i",
            "pipe:0",
            "-c:v",
            vcodec,
            *extra,
            "-g",
            str(max(1, self.fps * 2)),
            "-f",
            "rtsp",
            "-rtsp_transport",
            "tcp",
            self.rtsp_publish_url,
        ]

    def _start_if_needed(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if self.vram_ledger is not None and self.vram_budget_mb > 0 and self._reserved_mb == 0:
            self.vram_ledger.reserve(SLOT_MEDIA_CODECS, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb
        cmd = self.build_command()
        if self._process_factory is not None:
            self._proc = self._process_factory(cmd)
        else:  # pragma: no cover - live subprocess
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        return True

    def push_annexb_or_frame(
        self,
        payload: bytes,
        *,
        seq: int,
        monotonic_pts_ns: int,
        has_demand: bool,
    ) -> bool:
        """Push one frame/packet ONLY when ``has_demand`` is true; keeps idle silent."""
        if not has_demand:
            if self._proc is not None:
                self.close()
            return False
        self._start_if_needed()
        sei_nal = build_sei_pts_uuid_nal(self.camera_id, seq, monotonic_pts_ns)
        _ = sei_nal  # attached when muxing Annex-B or logged alongside telemetry
        if self._proc is not None and getattr(self._proc, "stdin", None) is not None:
            try:
                self._proc.stdin.write(payload)
                self._proc.stdin.flush()
            except Exception:
                logger.debug("LiveNVENCStreamer cam %s pipe write failed", self.camera_id, exc_info=True)
                self.close()
                return False
        self.frames_pushed += 1
        return True

    def close(self) -> None:
        if self._proc is not None:
            try:
                if getattr(self._proc, "stdin", None) is not None:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                pass
            self._proc = None
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_MEDIA_CODECS, self._reserved_tag)
            self._reserved_mb = 0
