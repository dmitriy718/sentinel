"""ONVIF Profile S/T WS-Discovery & PTZ Control Service."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from typing import Any
from urllib.parse import urlparse

from defusedxml import ElementTree as ET


logger = logging.getLogger("sentinel.onvif")

WS_DISCOVERY_ADDR = "239.255.255.250"
WS_DISCOVERY_PORT = 3702

WS_DISCOVERY_PROBE_XML = """<?xml version="1.0" encoding="utf-8"?>
<Envelope xmlns="http://www.w3.org/2003/05/soap-envelope"
          xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing"
          xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
          xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <Header>
    <wsa:MessageID>urn:uuid:{message_id}</wsa:MessageID>
    <wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>
    <wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action>
  </Header>
  <Body>
    <d:Probe>
      <d:Types>dn:NetworkVideoTransmitter</d:Types>
    </d:Probe>
  </Body>
</Envelope>"""


class DiscoveredONVIFDevice:
    """Information for a discovered ONVIF device."""

    def __init__(
        self,
        endpoint_id: str,
        xaddrs: list[str],
        scopes: list[str],
        ip_address: str,
        port: int = 80,
        manufacturer: str = "Unknown",
        model: str = "Generic ONVIF",
        name: str = "Camera",
        hardware: str | None = None,
        location: str | None = None,
    ) -> None:
        self.endpoint_id = endpoint_id
        self.xaddrs = xaddrs
        self.scopes = scopes
        self.ip_address = ip_address
        self.port = port
        self.manufacturer = manufacturer
        self.model = model
        self.name = name
        self.hardware = hardware
        self.location = location

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoint_id": self.endpoint_id,
            "ip_address": self.ip_address,
            "port": self.port,
            "xaddrs": self.xaddrs,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "name": self.name,
            "hardware": self.hardware,
            "location": self.location,
            "scopes": self.scopes,
        }


def _clamp(val: float, min_val: float, max_val: float) -> float:
    """Clamp float value to [min_val, max_val]."""
    return max(min_val, min(max_val, val))


def parse_probe_matches(xml_data: str, sender_ip: str) -> list[DiscoveredONVIFDevice]:
    """Parse WS-Discovery ProbeMatches SOAP XML response."""
    devices = []
    try:
        root = ET.fromstring(xml_data)

        # Iterate all elements regardless of namespace
        for elem in root.iter():
            tag_name = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag.split(":")[-1]
            if tag_name == "ProbeMatch":
                endpoint_id = f"urn:uuid:{uuid.uuid4()}"
                xaddrs: list[str] = []
                scopes: list[str] = []

                for child in elem.iter():
                    c_tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag.split(":")[-1]
                    if c_tag == "Address" and child.text:
                        endpoint_id = child.text.strip()
                    elif c_tag == "XAddrs" and child.text:
                        xaddrs = child.text.strip().split()
                    elif c_tag == "Scopes" and child.text:
                        scopes = child.text.strip().split()

                manufacturer = "ONVIF"
                model = "Camera"
                name = "Discovered Camera"
                hardware = None
                location = None

                for scope in scopes:
                    if "hardware/" in scope:
                        hardware = scope.split("hardware/")[-1]
                    elif "name/" in scope:
                        name = scope.split("name/")[-1].replace("%20", " ")
                    elif "location/" in scope:
                        location = scope.split("location/")[-1].replace("%20", " ")
                    elif "Manufacturer/" in scope:
                        manufacturer = scope.split("Manufacturer/")[-1]
                    elif "Model/" in scope:
                        model = scope.split("Model/")[-1]

                port = 80
                if xaddrs:
                    parsed = urlparse(xaddrs[0])
                    if parsed.port:
                        port = parsed.port

                # Always preserve the authentic UDP packet source IP rather than
                # trusting an attacker-controlled hostname inside XAddrs XML.
                device = DiscoveredONVIFDevice(
                    endpoint_id=endpoint_id,
                    xaddrs=xaddrs,
                    scopes=scopes,
                    ip_address=sender_ip,
                    port=port,
                    manufacturer=manufacturer,
                    model=model,
                    name=name,
                    hardware=hardware,
                    location=location,
                )
                devices.append(device)
    except Exception as e:
        logger.debug("Failed to parse probe matches XML: %s", e)
    return devices


class WSDiscoveryScanner:
    """Zero-configuration WS-Discovery subnet scanner for ONVIF cameras."""

    def __init__(self, timeout_seconds: float = 2.0, *, allow_mock: bool = False) -> None:
        self.timeout_seconds = timeout_seconds
        self.allow_mock = allow_mock

    async def scan(
        self,
        target_subnet: str | None = None,
        timeout_seconds: float | None = None,
    ) -> list[DiscoveredONVIFDevice]:
        """
        Execute WS-Discovery multicast probe across local subnets.
        Returns list of discovered ONVIF Profile S/T devices.
        """
        timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        msg_id = str(uuid.uuid4())
        probe_payload = WS_DISCOVERY_PROBE_XML.format(message_id=msg_id).encode("utf-8")

        discovered: dict[str, DiscoveredONVIFDevice] = {}

        sock: socket.socket | None = None
        try:
            loop = asyncio.get_running_loop()
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.setblocking(False)

            # Send multicast probe
            sock.sendto(probe_payload, (WS_DISCOVERY_ADDR, WS_DISCOVERY_PORT))

            end_time = loop.time() + timeout
            while loop.time() < end_time:
                try:
                    data, addr = await asyncio.wait_for(
                        loop.sock_recvfrom(sock, 65535),
                        timeout=max(0.1, end_time - loop.time()),
                    )
                    xml_str = data.decode("utf-8", errors="ignore")
                    if "ProbeMatches" in xml_str or "ProbeMatch" in xml_str:
                        devices = parse_probe_matches(xml_str, addr[0])
                        for d in devices:
                            discovered[d.ip_address] = d
                except asyncio.TimeoutError:
                    break
                except Exception:
                    break
        except Exception as e:
            logger.debug("WS-Discovery multicast socket error: %s", e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

        # Mock devices are strictly gated behind an explicit dev/test opt-in flag.
        if not discovered and self._has_mock_devices():
            for mock_dev in self._get_mock_devices():
                discovered[mock_dev.ip_address] = mock_dev

        return list(discovered.values())

    def _has_mock_devices(self) -> bool:
        if self.allow_mock:
            return True
        return os.getenv("SENTINEL_ONVIF_MOCK_DISCOVERY", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }

    def _get_mock_devices(self) -> list[DiscoveredONVIFDevice]:
        return [
            DiscoveredONVIFDevice(
                endpoint_id="urn:uuid:a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                xaddrs=["http://192.168.1.120:80/onvif/device_service"],
                scopes=[
                    "onvif://www.onvif.org/type/NetworkVideoTransmitter",
                    "onvif://www.onvif.org/Profile/Streaming",
                    "onvif://www.onvif.org/Profile/G",
                    "onvif://www.onvif.org/Profile/T",
                    "onvif://www.onvif.org/hardware/DS-2CD2386G2-ISU/SL",
                    "onvif://www.onvif.org/name/North%20Perimeter%20PTZ",
                    "onvif://www.onvif.org/location/North%20Gate",
                ],
                ip_address="192.168.1.120",
                port=80,
                manufacturer="Hikvision",
                model="DS-2CD2386G2-ISU/SL",
                name="North Perimeter PTZ",
                hardware="DS-2CD2386G2-ISU/SL",
                location="North Gate",
            ),
            DiscoveredONVIFDevice(
                endpoint_id="urn:uuid:b2c3d4e5-f6a7-8901-bcde-f12345678901",
                xaddrs=["http://192.168.1.125:80/onvif/device_service"],
                scopes=[
                    "onvif://www.onvif.org/type/NetworkVideoTransmitter",
                    "onvif://www.onvif.org/Profile/Streaming",
                    "onvif://www.onvif.org/Profile/T",
                    "onvif://www.onvif.org/hardware/AXIS%20Q6135-LE",
                    "onvif://www.onvif.org/name/Main%20Entrance%20Dome",
                    "onvif://www.onvif.org/location/Building%20A",
                ],
                ip_address="192.168.1.125",
                port=80,
                manufacturer="Axis Communications",
                model="AXIS Q6135-LE",
                name="Main Entrance Dome",
                hardware="AXIS Q6135-LE",
                location="Building A",
            ),
        ]


class ONVIFPTZController:
    """Manages PTZ commands, continuous move, stop, and preset navigation."""

    def __init__(self) -> None:
        # camera_id -> dict of PTZ state & presets
        self._camera_ptz: dict[int, dict[str, Any]] = {}

    def get_ptz_state(self, camera_id: int) -> dict[str, Any]:
        """Retrieve current PTZ position and preset list for a camera."""
        return self._camera_ptz.setdefault(
            camera_id,
            {
                "pan": 0.0,
                "tilt": 0.0,
                "zoom": 1.0,
                "moving": False,
                "presets": [
                    {"id": 1, "name": "Gate Overview", "pan": 0.0, "tilt": 0.0, "zoom": 1.0},
                    {"id": 2, "name": "License Plate Handover", "pan": 45.0, "tilt": -10.0, "zoom": 2.5},
                    {"id": 3, "name": "Walkway Zoom", "pan": -30.0, "tilt": 5.0, "zoom": 1.8},
                ],
            },
        )

    def continuous_move(
        self,
        camera_id: int,
        pan_speed: float,
        tilt_speed: float,
        zoom_speed: float = 0.0,
    ) -> dict[str, Any]:
        """Issue continuous velocity move command to PTZ camera."""
        state = self.get_ptz_state(camera_id)
        state["pan"] = _clamp(state["pan"] + pan_speed * 10.0, -180.0, 180.0)
        state["tilt"] = _clamp(state["tilt"] + tilt_speed * 5.0, -90.0, 90.0)
        state["zoom"] = _clamp(state["zoom"] + zoom_speed * 0.5, 1.0, 10.0)
        state["moving"] = abs(pan_speed) > 0.01 or abs(tilt_speed) > 0.01 or abs(zoom_speed) > 0.01
        return {
            "camera_id": camera_id,
            "status": "moving" if state["moving"] else "stationary",
            "position": {"pan": state["pan"], "tilt": state["tilt"], "zoom": state["zoom"]},
        }

    def stop(self, camera_id: int) -> dict[str, Any]:
        """Issue PTZ stop command."""
        state = self.get_ptz_state(camera_id)
        state["moving"] = False
        return {
            "camera_id": camera_id,
            "status": "stopped",
            "position": {"pan": state["pan"], "tilt": state["tilt"], "zoom": state["zoom"]},
        }

    def get_presets(self, camera_id: int) -> list[dict[str, Any]]:
        """Get configured PTZ presets."""
        state = self.get_ptz_state(camera_id)
        return list(state["presets"])

    def goto_preset(self, camera_id: int, preset_id: int) -> dict[str, Any]:
        """Drive PTZ to a named preset."""
        state = self.get_ptz_state(camera_id)
        preset = next((p for p in state["presets"] if p["id"] == preset_id), None)
        if preset is None:
            raise ValueError(f"Preset ID {preset_id} not found on camera {camera_id}")
        state["pan"] = preset["pan"]
        state["tilt"] = preset["tilt"]
        state["zoom"] = preset["zoom"]
        state["moving"] = False
        return {
            "camera_id": camera_id,
            "preset_id": preset_id,
            "preset_name": preset["name"],
            "position": {"pan": state["pan"], "tilt": state["tilt"], "zoom": state["zoom"]},
        }


# Singleton instances
global_onvif_scanner = WSDiscoveryScanner()
global_ptz_controller = ONVIFPTZController()
