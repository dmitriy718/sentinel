#!/usr/bin/env python3
"""Sentinel Camera Bridge: share USB cameras on this computer with a Sentinel server.

Run this on the computer the cameras are plugged into (for example, a desktop
next to the cameras while Sentinel runs on a GPU server elsewhere). It publishes
each camera as an authenticated RTSP stream that Sentinel's first-run wizard can
discover and add as networked cameras.

    python3 camera_bridge.py list          # show detected cameras
    python3 camera_bridge.py run           # start streaming (Ctrl+C to stop)
    python3 camera_bridge.py install       # run automatically at login (systemd --user)
    python3 camera_bridge.py show          # print the address and password for the wizard

Requirements: Linux with V4L2 cameras and ffmpeg. The pinned MediaMTX server is
downloaded once and verified by SHA-256. Only standard-library Python is used.

Streams are protected with a generated password. Use it only on your LAN or a
private network such as Tailscale; RTSP is not encrypted on the wire.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import platform
import secrets
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MEDIAMTX_VERSION = "v1.22.1"
MEDIAMTX_SHA256 = {
    "amd64": "654fefeaefacec7af6b439ab918cddef24189111a50a6df23ee29aa0c0c31d13",
    "arm64": "8e87db9faa4f875a1edbae708cfc817ded30ea24a0a249a7f30ae46015d53bf7",
}
MEDIAMTX_URL = (
    "https://github.com/bluenviron/mediamtx/releases/download/"
    "{version}/mediamtx_{version}_linux_{arch}.tar.gz"
)
RTSP_PORT = 8554
API_PORT = 9997
HOME = Path(os.environ.get("SENTINEL_BRIDGE_HOME", Path.home() / ".config" / "sentinel-bridge"))

# struct v4l2_capability is 104 bytes; VIDIOC_QUERYCAP = _IOR('V', 0, 104)
_VIDIOC_QUERYCAP = 0x80685600
_V4L2_CAP_VIDEO_CAPTURE = 0x00000001
_V4L2_CAP_DEVICE_CAPS = 0x80000000


@dataclass(frozen=True)
class Camera:
    device: str
    name: str
    bus: str


def detect_cameras() -> list[Camera]:
    """Video capture nodes only (skips metadata nodes UVC cameras also expose)."""
    found: list[Camera] = []
    numeric_nodes: list[Path] = []
    for node in Path("/dev").glob("video*"):
        if not node.name[5:].isdigit():
            continue
        numeric_nodes.append(node)
    for node in sorted(numeric_nodes, key=lambda p: int(p.name[5:])):
        try:
            fd = os.open(node, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            raw = fcntl.ioctl(fd, _VIDIOC_QUERYCAP, bytes(104))
        except OSError:
            continue
        finally:
            os.close(fd)
        driver, card, bus, _version, caps, device_caps = struct.unpack("16s32s32sIII", raw[:92])
        effective = device_caps if caps & _V4L2_CAP_DEVICE_CAPS else caps
        if effective & _V4L2_CAP_VIDEO_CAPTURE:
            found.append(
                Camera(
                    device=str(node),
                    name=card.split(b"\0", 1)[0].decode(errors="replace").strip() or driver.decode(errors="replace"),
                    bus=bus.split(b"\0", 1)[0].decode(errors="replace"),
                )
            )
    return found


_ALLOWED_MEDIAMTX_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)


class _HTTPSRedirectGuard(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in _ALLOWED_MEDIAMTX_HOSTS:
            raise SystemExit(f"Blocked unsafe MediaMTX download redirect: {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _write_private_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(path, mode)


def _state() -> dict:
    path = HOME / "bridge.json"
    if path.exists():
        return json.loads(path.read_text())
    HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(HOME, 0o700)
    state = {
        "read_password": secrets.token_urlsafe(18),
        "publish_password": secrets.token_urlsafe(18),
    }
    _write_private_bytes(path, json.dumps(state, indent=2).encode("utf-8"), mode=0o600)
    return state


def _arch() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise SystemExit(f"Unsupported architecture: {machine}")


def ensure_mediamtx() -> Path:
    binary = HOME / f"mediamtx-{MEDIAMTX_VERSION}"
    if binary.exists():
        return binary
    arch = _arch()
    url = MEDIAMTX_URL.format(version=MEDIAMTX_VERSION, arch=arch)
    print(f"Downloading MediaMTX {MEDIAMTX_VERSION} ({arch})...")
    opener = urllib.request.build_opener(_HTTPSRedirectGuard())
    with opener.open(url, timeout=60) as response:
        data = response.read(64 * 1024 * 1024)
    digest = hashlib.sha256(data).hexdigest()
    if digest != MEDIAMTX_SHA256[arch]:
        raise SystemExit(f"MediaMTX checksum mismatch ({digest}); refusing to run it")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        member = archive.getmember("mediamtx")
        extracted = archive.extractfile(member)
        if extracted is None:
            raise SystemExit("MediaMTX archive is missing the server binary")
        _write_private_bytes(binary, extracted.read(), mode=0o700)
    return binary


def _supports_mjpeg(device: str, ffmpeg: str) -> bool:
    """MJPEG keeps several USB cameras within one hub's bandwidth."""
    try:
        listing = subprocess.run(
            [ffmpeg, "-hide_banner", "-f", "v4l2", "-list_formats", "compressed", "-i", device],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return False
    return "mjpeg" in (listing.stdout + listing.stderr).lower()


def _ffmpeg_command(camera: Camera, path: str, state: dict, width: int, height: int, fps: int) -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is required (for example: sudo apt install ffmpeg)")
    target = f"rtsp://publisher:{state['publish_password']}@127.0.0.1:{RTSP_PORT}/{path}"
    input_format = "-input_format mjpeg " if _supports_mjpeg(camera.device, ffmpeg) else ""
    return (
        f"{shlex.quote(ffmpeg)} -hide_banner -loglevel fatal -f v4l2 {input_format}-framerate {int(fps)} "
        f"-video_size {int(width)}x{int(height)} -i {shlex.quote(camera.device)} -c:v libx264 -preset veryfast "
        f"-tune zerolatency -pix_fmt yuv420p -g {int(fps) * 2} -b:v 2500k -f rtsp -rtsp_transport tcp -pkt_size 1400 {shlex.quote(target)}"
    )


def _normalize_api_address(api_bind: str) -> str:
    raw = str(api_bind)
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() or c in "\"'`$;\\" for c in raw):
        raise ValueError(f"Invalid api_bind address: {api_bind!r}")
    cleaned = raw.strip() or f"127.0.0.1:{API_PORT}"
    if cleaned.startswith("["):
        return cleaned if "]:" in cleaned else f"{cleaned}:{API_PORT}"
    if ":" not in cleaned:
        return f"{cleaned}:{API_PORT}"
    return cleaned


def write_config(
    cameras: list[Camera],
    state: dict,
    width: int,
    height: int,
    fps: int,
    api_bind: str = f"127.0.0.1:{API_PORT}",
) -> Path:
    api_address = _normalize_api_address(api_bind)
    lines = [
        "logLevel: info",
        "api: yes",
        f"apiAddress: {api_address}",
        "rtsp: yes",
        f"rtspAddress: :{RTSP_PORT}",
        "rtmp: no",
        "hls: no",
        "webrtc: no",
        "srt: no",
        "moq: no",
        "rtspTransports: [tcp]",
        "authMethod: internal",
        "authInternalUsers:",
        "  - user: publisher",
        f"    pass: {json.dumps(state['publish_password'])}",
        "    ips: ['127.0.0.1', '::1']",
        "    permissions:",
        "      - action: publish",
        "  - user: sentinel",
        f"    pass: {json.dumps(state['read_password'])}",
        "    ips: []",
        "    permissions:",
        "      - action: read",
        "      - action: api",
        "paths:",
    ]
    for index, camera in enumerate(cameras, start=1):
        path = f"cam{index}"
        lines += [
            f"  {path}:",
            f"    runOnInit: {json.dumps(_ffmpeg_command(camera, path, state, width, height, fps))}",
            "    runOnInitRestart: yes",
        ]
    config = HOME / "mediamtx.yml"
    _write_private_bytes(config, ("\n".join(lines) + "\n").encode("utf-8"), mode=0o600)
    _write_private_bytes(
        HOME / "cameras.json",
        json.dumps(
            [{"path": f"cam{i}", "device": c.device, "name": c.name} for i, c in enumerate(cameras, 1)],
            indent=2,
        ).encode("utf-8"),
        mode=0o600,
    )
    return config


def _addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        output = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
        addresses.update(a for a in output.split() if ":" not in a)
    except Exception:
        pass
    if not addresses:
        addresses.add(socket.gethostbyname(socket.gethostname()))
    return sorted(addresses)


def cmd_list(_args) -> None:
    cameras = detect_cameras()
    if not cameras:
        print("No USB/V4L2 cameras detected. Check that they are plugged in (lsusb, ls /dev/video*).")
        return
    for index, camera in enumerate(cameras, start=1):
        print(f"cam{index}: {camera.name} ({camera.device}, {camera.bus})")


def cmd_show(_args) -> None:
    state = _state()
    print("In Sentinel's setup wizard choose 'Networked' > 'Cameras on another computer' and enter:")
    for address in _addresses():
        print(f"  Address:  {address}")
    print("  Username: sentinel")
    print(f"  Password: {state['read_password']}")


def cmd_run(args) -> None:
    cameras = detect_cameras()
    if not cameras:
        raise SystemExit("No cameras detected; nothing to share.")
    state = _state()
    config = write_config(cameras, state, args.width, args.height, args.fps, args.api_bind)
    binary = ensure_mediamtx()
    for index, camera in enumerate(cameras, start=1):
        print(f"Sharing cam{index}: {camera.name} ({camera.device})")
    cmd_show(args)
    os.execv(str(binary), [str(binary), str(config)])


def cmd_install(args) -> None:
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    unit = unit_dir / "sentinel-camera-bridge.service"
    unit.write_text(
        "[Unit]\nDescription=Sentinel Camera Bridge\nAfter=network-online.target\n\n"
        "[Service]\n"
        f"ExecStart={sys.executable} {script} run --width {args.width} --height {args.height} --fps {args.fps} --api-bind {shlex.quote(args.api_bind)}\n"
        "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n"
    )
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    subprocess.run(["systemctl", "--user", "enable", "--now", "sentinel-camera-bridge"], check=False)
    print(f"Installed {unit}. Check status with: systemctl --user status sentinel-camera-bridge")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list").set_defaults(func=cmd_list)
    sub.add_parser("show").set_defaults(func=cmd_show)
    for name, func in (("run", cmd_run), ("install", cmd_install)):
        p = sub.add_parser(name)
        p.add_argument("--width", type=int, default=1280)
        p.add_argument("--height", type=int, default=720)
        p.add_argument("--fps", type=int, default=15)
        p.add_argument(
            "--api-bind",
            default=f"127.0.0.1:{API_PORT}",
            help=f"MediaMTX control API bind address (default: 127.0.0.1:{API_PORT}; pass <lan-ip>:{API_PORT} for remote wizard discovery)",
        )
        p.set_defaults(func=func)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
