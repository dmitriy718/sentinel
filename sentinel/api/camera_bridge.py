"""Discover and add cameras shared by a Sentinel Camera Bridge on another computer.

The bridge (``scripts/camera_bridge.py``) runs next to USB cameras and publishes
them as authenticated RTSP streams via MediaMTX. The setup wizard asks for the
bridge's address and password; Sentinel lists the streams through the bridge's
API and adds the chosen ones as networked cameras.

To avoid server-side request forgery, Sentinel only contacts bridges on private
networks: RFC 1918, carrier-grade NAT ranges used by Tailscale (100.64.0.0/10),
and IPv6 unique-local addresses.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.user import User

router = APIRouter(prefix="/api/camera-bridge", tags=["cameras"])

BRIDGE_API_PORT = 9997
BRIDGE_RTSP_PORT = 8554
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_PATH_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9 _.\-]{1,128}$")
_MAX_RESPONSE_BYTES = 256 * 1024


class BridgeCredentials(BaseModel):
    host: str = Field(..., min_length=1, max_length=253)
    username: str = Field("sentinel", min_length=1, max_length=64)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("host")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", value):
            raise ValueError("Enter an IP address or host name")
        return value.strip("[]")


class BridgeCameraChoice(BaseModel):
    path: str
    name: str

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        if not _PATH_RE.match(value):
            raise ValueError("Invalid stream name")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not _NAME_RE.match(value):
            raise ValueError("Camera name may only contain letters, numbers, spaces, - _ .")
        return value


class BridgeAddRequest(BridgeCredentials):
    cameras: list[BridgeCameraChoice] = Field(..., min_length=1, max_length=16)


def _allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return address.is_private or address in _CGNAT
    return address.is_private  # includes fc00::/7 unique-local


async def resolve_private_host(host: str) -> str:
    """Resolve and require a private-network address; returns the IP to use."""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail="Bridge address could not be resolved") from exc
    addresses = {ipaddress.ip_address(info[4][0]) for info in infos}
    if not addresses or not all(_allowed(a) for a in addresses):
        raise HTTPException(
            status_code=400,
            detail="Bridges must be on your local network or a private network such as Tailscale",
        )
    chosen = sorted(addresses, key=lambda a: a.version)[0]
    return f"[{chosen}]" if chosen.version == 6 else str(chosen)


async def list_bridge_streams(creds: BridgeCredentials) -> tuple[str, list[dict[str, Any]]]:
    ip = await resolve_private_host(creds.host)
    url = f"http://{ip}:{BRIDGE_API_PORT}/v3/paths/list"
    try:
        async with httpx.AsyncClient(timeout=4.0, follow_redirects=False) as client:
            async with client.stream("GET", url, auth=(creds.username, creds.password)) as response:
                if response.status_code in (401, 403):
                    raise HTTPException(status_code=401, detail="The bridge rejected the username or password")
                if response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Unexpected response from the camera bridge")
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > _MAX_RESPONSE_BYTES:
                        raise HTTPException(status_code=502, detail="Unexpected response from the camera bridge")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not reach the camera bridge at that address") from exc
    try:
        items = json.loads(bytes(buf)).get("items", [])
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=502, detail="Unexpected response from the camera bridge") from exc
    streams = []
    for item in items[:16]:
        name = str(item.get("name", ""))
        if not _PATH_RE.match(name):
            continue
        tracks = item.get("tracks") or []
        streams.append(
            {
                "path": name,
                "ready": bool(item.get("ready")),
                "tracks": [str(t) for t in tracks][:4],
            }
        )
    return ip, streams


def _stream_url(ip: str, creds: BridgeCredentials, path: str) -> str:
    user = quote(creds.username, safe="")
    password = quote(creds.password, safe="")
    return f"rtsp://{user}:{password}@{ip}:{BRIDGE_RTSP_PORT}/{path}"


_BRIDGE_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "camera_bridge.py"


@router.get("/script", summary="Download the Sentinel Camera Bridge script")
async def download_bridge_script(user: User = Depends(get_current_user)) -> Response:
    """Single-file, standard-library script to run on the computer with the cameras."""
    require_write_access(user)
    if not _BRIDGE_SCRIPT.is_file():
        raise HTTPException(status_code=404, detail="Bridge script is not installed")
    return Response(
        content=_BRIDGE_SCRIPT.read_bytes(),
        media_type="text/x-python",
        headers={"Content-Disposition": 'attachment; filename="camera_bridge.py"'},
    )


@router.post("/discover", summary="List cameras shared by a camera bridge")
async def discover_bridge(
    body: BridgeCredentials,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    require_write_access(user)
    ip, streams = await list_bridge_streams(body)
    return {"host": body.host, "address": ip, "streams": streams}


@router.post("/add", status_code=status.HTTP_201_CREATED, summary="Add bridge cameras")
async def add_bridge_cameras(
    body: BridgeAddRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    ip, streams = await list_bridge_streams(body)
    available = {s["path"] for s in streams}
    missing = [c.path for c in body.cameras if c.path not in available]
    if missing:
        raise HTTPException(status_code=404, detail=f"Not shared by this bridge: {', '.join(missing)}")
    from sentinel.api.cameras import CameraCreate, create_camera

    created = []
    for choice in body.cameras:
        # Same path as manual creation: license limit, duplicate detection,
        # encryption of the credentialed URL, audit, and stream mapping.
        camera = await create_camera(
            body=CameraCreate(
                name=choice.name,
                source_type="rtsp",
                source_uri=_stream_url(ip, body, choice.path),
                resolution="1280x720",
                fps=15,
            ),
            user=user,
            session=session,
        )
        created.append({"id": camera.id, "name": camera.name, "path": choice.path})
    return {"created": created}
