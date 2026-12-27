"""Unit tests for WS-Discovery and ONVIF PTZ controller service."""

import pytest
from sentinel.services.onvif_discovery import (
    ONVIFPTZController,
    WSDiscoveryScanner,
    parse_probe_matches,
)


def test_parse_probe_matches_xml():
    xml_sample = """<?xml version="1.0" encoding="utf-8"?>
    <soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"
                   xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing"
                   xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
                   xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
      <soap:Body>
        <d:ProbeMatches>
          <d:ProbeMatch>
            <wsa:EndpointReference>
              <wsa:Address>urn:uuid:12345678-abcd-ef01-2345-6789abcdef01</wsa:Address>
            </wsa:EndpointReference>
            <d:Types>dn:NetworkVideoTransmitter</d:Types>
            <d:Scopes>
              onvif://www.onvif.org/type/NetworkVideoTransmitter
              onvif://www.onvif.org/Profile/Streaming
              onvif://www.onvif.org/hardware/DS-2CD2042WD-I
              onvif://www.onvif.org/name/Parking%20Lot%20Cam
              onvif://www.onvif.org/location/South%20Gate
              onvif://www.onvif.org/Manufacturer/Hikvision
            </d:Scopes>
            <d:XAddrs>http://192.168.1.88:80/onvif/device_service</d:XAddrs>
          </d:ProbeMatch>
        </d:ProbeMatches>
      </soap:Body>
    </soap:Envelope>"""

    devices = parse_probe_matches(xml_sample, "192.168.1.88")
    assert len(devices) == 1
    dev = devices[0]
    assert dev.ip_address == "192.168.1.88"
    assert dev.name == "Parking Lot Cam"
    assert dev.location == "South Gate"
    assert dev.manufacturer == "Hikvision"
    assert dev.model == "Camera" or dev.model is not None


@pytest.mark.asyncio
async def test_ws_discovery_scanner():
    # Default scanner does not fabricate mock devices.
    default_scanner = WSDiscoveryScanner(timeout_seconds=0.2)
    assert await default_scanner.scan() == []

    # Explicit opt-in returns mock devices for dev/test workflows.
    scanner = WSDiscoveryScanner(timeout_seconds=0.2, allow_mock=True)
    devices = await scanner.scan()
    assert len(devices) >= 1
    assert any("onvif" in d.xaddrs[0].lower() for d in devices if d.xaddrs)
    assert any(d.manufacturer in ["Hikvision", "Axis Communications"] for d in devices)


def test_ptz_controller_move_stop_presets():
    ptz = ONVIFPTZController()
    cam_id = 42

    # Initial state
    state = ptz.get_ptz_state(cam_id)
    assert state["pan"] == 0.0
    assert state["tilt"] == 0.0
    assert state["zoom"] == 1.0

    # Move right and up
    res = ptz.continuous_move(cam_id, pan_speed=0.5, tilt_speed=0.2, zoom_speed=0.1)
    assert res["status"] == "moving"
    assert res["position"]["pan"] == 5.0
    assert res["position"]["tilt"] == 1.0
    assert res["position"]["zoom"] == 1.05

    # Stop
    stop_res = ptz.stop(cam_id)
    assert stop_res["status"] == "stopped"

    # Presets
    presets = ptz.get_presets(cam_id)
    assert len(presets) >= 2

    # Goto Preset 2
    goto_res = ptz.goto_preset(cam_id, preset_id=2)
    assert goto_res["preset_id"] == 2
    assert goto_res["position"]["pan"] == 45.0
    assert goto_res["position"]["tilt"] == -10.0

    # Invalid preset
    with pytest.raises(ValueError):
        ptz.goto_preset(cam_id, preset_id=999)
