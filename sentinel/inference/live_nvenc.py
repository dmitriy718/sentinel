"""Hardware NVENC low-latency streamer and SEI monotonic PTS UUID encoder (F4.02)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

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


def _redact_rtsp_url(url: str) -> str:
    """Strip credentials from RTSP URLs before emitting log messages."""
    try:
        parts = urlsplit(str(url))
        if parts.username is not None or parts.password is not None:
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = f"***@{host}:{parts.port}" if parts.port else f"***@{host}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "<redacted-rtsp-url>"
    return str(url)


def build_rtsp_publish_url(
    rtsp_base_url: str,
    camera_id: int,
    publish_secret: str | None = None,
    *,
    username: str = "sentinel",
) -> str:
    """Build an internal RTSP publish URL for ``cam_<camera_id>`` with optional secret."""
    raw = (rtsp_base_url or "rtsp://mediamtx:8554").strip()
    if "://" not in raw:
        raw = f"rtsp://{raw}"
    parts = urlsplit(raw)
    scheme = parts.scheme or "rtsp"
    host = parts.hostname or "mediamtx"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parts.port or 8554
    secret = (publish_secret or "").strip()
    if secret:
        user_part = quote(username, safe="")
        pass_part = quote(secret, safe="")
        netloc = f"{user_part}:{pass_part}@{host}:{port}"
    else:
        netloc = f"{host}:{port}"
    return urlunsplit((scheme, netloc, f"/cam_{int(camera_id)}", "", ""))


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
        # Honest SEI status: raw BGR24 frames piped to FFmpeg/GStreamer do not
        # carry Annex-B SEI UUID NALs in the encoded bitstream; overlay sync
        # uses sideband Redis perception packets until bitstream muxing lands.
        self.sei_embedded: bool = False
        self.sei_sync_mode: str = "sideband_redis"
        self.last_sei_seq: int | None = None
        self.last_sei_pts_ns: int | None = None

    @property
    def active(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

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
        try:
            if self._process_factory is not None:
                self._proc = self._process_factory(cmd)
            else:  # pragma: no cover - live subprocess
                self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except Exception:
            logger.debug(
                "LiveNVENCStreamer cam %s failed to spawn (%s)",
                self.camera_id,
                _redact_rtsp_url(self.rtsp_publish_url),
                exc_info=True,
            )
            self.close()
            raise
        return True

    def start(self) -> bool:
        """Start the encoder process and reserve ``SLOT_MEDIA_CODECS`` if not running."""
        return self._start_if_needed()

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
        try:
            self._start_if_needed()
        except Exception:
            logger.debug("LiveNVENCStreamer cam %s failed to start", self.camera_id, exc_info=True)
            self.close()
            return False
        self.last_sei_seq = int(seq)
        self.last_sei_pts_ns = int(monotonic_pts_ns)
        self.sei_embedded = False
        self.sei_sync_mode = "sideband_redis"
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

    def status(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "active": self.active,
            "encoder": self._encoder,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frames_pushed": self.frames_pushed,
            "vram_reserved_mb": self._reserved_mb,
            "sei_embedded": self.sei_embedded,
            "sei_sync_mode": self.sei_sync_mode,
        }

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        try:
            if proc is not None:
                try:
                    if getattr(proc, "stdin", None) is not None:
                        proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                except Exception:
                    pass
        finally:
            if self.vram_ledger is not None and self._reserved_mb > 0:
                self.vram_ledger.release(SLOT_MEDIA_CODECS, self._reserved_tag)
                self._reserved_mb = 0


@dataclass
class _CameraEncoderEntry:
    streamer: Any
    last_demand_at: float
    width: int
    height: int
    fps: int


class LiveEncoderManager:
    """Demand-gated lifecycle manager for per-camera :class:`LiveNVENCStreamer` encoders."""

    def __init__(
        self,
        *,
        vram_ledger: VRAMLedger | None = None,
        rtsp_base_url: str = "rtsp://mediamtx:8554",
        publish_secret: str | None = None,
        idle_stop_s: float = 30.0,
        vram_budget_mb_per_camera: int = 48,
        streamer_factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        capability: NVENCCapability | None = None,
    ) -> None:
        self.vram_ledger = vram_ledger
        self.rtsp_base_url = rtsp_base_url
        self._publish_secret = (publish_secret or "").strip() or None
        self.idle_stop_s = max(0.0, float(idle_stop_s))
        self.vram_budget_mb_per_camera = max(0, int(vram_budget_mb_per_camera))
        self._streamer_factory = streamer_factory
        self._clock = clock
        self._capability = capability or detect_nvenc_capability()
        self._lock = threading.Lock()
        self._entries: dict[int, _CameraEncoderEntry] = {}
        self._closed_frames_pushed = 0
        self.start_errors = 0

    def set_vram_ledger(self, vram_ledger: VRAMLedger | None) -> None:
        """Update the VRAM ledger used for future encoder reservations."""
        with self._lock:
            self.vram_ledger = vram_ledger

    def _close_entry_locked(self, camera_id: int) -> bool:
        entry = self._entries.pop(int(camera_id), None)
        if entry is None:
            return False
        try:
            self._closed_frames_pushed += int(getattr(entry.streamer, "frames_pushed", 0))
            entry.streamer.close()
        except Exception:
            logger.debug("LiveEncoderManager cam %s close failed", camera_id, exc_info=True)
        return True

    def ensure_streaming(
        self,
        camera_id: int,
        width: int,
        height: int,
        fps: int,
        has_demand: bool,
    ) -> Any | None:
        """Ensure an encoder is running ONLY while WHEP demand is active; reap after ``idle_stop_s``."""
        cid = int(camera_id)
        now = self._clock()
        with self._lock:
            existing = self._entries.get(cid)
            if not has_demand:
                if existing is not None and (now - existing.last_demand_at) >= self.idle_stop_s:
                    self._close_entry_locked(cid)
                return None

            w = max(160, int(width))
            h = max(120, int(height))
            f = max(1, min(60, int(fps)))

            if existing is not None:
                geometry_same = (
                    existing.width == w and existing.height == h and existing.fps == f
                )
                is_active = bool(getattr(existing.streamer, "active", True))
                if geometry_same and is_active:
                    existing.last_demand_at = now
                    return existing.streamer
                self._close_entry_locked(cid)

            publish_url = build_rtsp_publish_url(
                self.rtsp_base_url, cid, self._publish_secret
            )
            if self._streamer_factory is not None:
                streamer = self._streamer_factory(
                    camera_id=cid,
                    rtsp_publish_url=publish_url,
                    width=w,
                    height=h,
                    fps=f,
                    vram_ledger=self.vram_ledger,
                    vram_budget_mb=self.vram_budget_mb_per_camera,
                )
            else:
                streamer = LiveNVENCStreamer(
                    camera_id=cid,
                    rtsp_publish_url=publish_url,
                    width=w,
                    height=h,
                    fps=f,
                    vram_ledger=self.vram_ledger,
                    vram_budget_mb=self.vram_budget_mb_per_camera,
                )

            try:
                if callable(getattr(streamer, "start", None)):
                    streamer.start()
            except Exception:
                self.start_errors += 1
                try:
                    streamer.close()
                except Exception:
                    pass
                logger.warning(
                    "LiveEncoderManager failed to start streamer for camera %s",
                    cid,
                    exc_info=True,
                )
                return None

            self._entries[cid] = _CameraEncoderEntry(
                streamer=streamer,
                last_demand_at=now,
                width=w,
                height=h,
                fps=f,
            )
            return streamer

    def push_frame(
        self,
        camera_id: int,
        payload: bytes,
        *,
        width: int,
        height: int,
        fps: int,
        seq: int,
        monotonic_pts_ns: int,
        has_demand: bool,
    ) -> bool:
        """Demand-gated frame push; stops and releases VRAM on idle timeout or write error."""
        streamer = self.ensure_streaming(camera_id, width, height, fps, has_demand)
        if streamer is None:
            return False
        try:
            ok = bool(
                streamer.push_annexb_or_frame(
                    payload,
                    seq=seq,
                    monotonic_pts_ns=monotonic_pts_ns,
                    has_demand=True,
                )
            )
        except Exception:
            logger.debug("LiveEncoderManager cam %s push failed", camera_id, exc_info=True)
            ok = False
        if not ok:
            self.stop_camera(camera_id)
            return False
        return True

    def reap_idle(self) -> list[int]:
        """Stop all camera encoders whose demand has been absent for ``idle_stop_s``."""
        now = self._clock()
        stopped: list[int] = []
        with self._lock:
            expired = [
                cid
                for cid, entry in self._entries.items()
                if (now - entry.last_demand_at) >= self.idle_stop_s
            ]
            for cid in expired:
                if self._close_entry_locked(cid):
                    stopped.append(cid)
        return sorted(stopped)

    def stop_camera(self, camera_id: int) -> bool:
        """Stop and release resources for a single camera encoder."""
        with self._lock:
            return self._close_entry_locked(int(camera_id))

    def stop_all(self) -> int:
        """Stop all active camera encoders and release all ``SLOT_MEDIA_CODECS`` reservations."""
        with self._lock:
            camera_ids = list(self._entries.keys())
            stopped = 0
            for cid in camera_ids:
                if self._close_entry_locked(cid):
                    stopped += 1
            return stopped

    def status(self) -> dict[str, Any]:
        """Return honest live encoder telemetry for ``sentinel:inference:status``."""
        with self._lock:
            entries = dict(self._entries)
            closed_frames = self._closed_frames_pushed
            start_errors = self.start_errors

        active_cameras = sorted(
            cid
            for cid, entry in entries.items()
            if bool(getattr(entry.streamer, "active", True))
        )
        total_frames = closed_frames + sum(
            int(getattr(entry.streamer, "frames_pushed", 0))
            for entry in entries.values()
        )
        sei_embedded = any(
            bool(getattr(entry.streamer, "sei_embedded", False))
            for entry in entries.values()
        )
        cameras_detail: dict[str, Any] = {}
        for cid, entry in sorted(entries.items()):
            status_fn = getattr(entry.streamer, "status", None)
            if callable(status_fn):
                cameras_detail[str(cid)] = status_fn()
        return {
            "enabled": True,
            "active_cameras": active_cameras,
            "nvenc_available": bool(self._capability.available),
            "encoder_name": self._capability.encoder_name,
            "is_jetson": bool(self._capability.is_jetson),
            "sei_embedded": sei_embedded,
            "sei_sync_mode": "sideband_redis",
            "total_frames_pushed": total_frames,
            "idle_stop_s": self.idle_stop_s,
            "start_errors": start_errors,
            "cameras": cameras_detail,
        }
