"""Real ONVIF Profile S/T SOAP WS-UsernameToken client & calm PTZ slew arbitrator (F4.10)."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import os
import threading
import time
from typing import Any
from urllib.parse import urlparse
from xml.sax.saxutils import escape

PRIORITY_IDLE = 0
PRIORITY_ACOUSTIC = 10
PRIORITY_THERMAL = 20
PRIORITY_CRITICAL = 30
PRIORITY_MANUAL = 40


@dataclass(frozen=True)
class SlewDecision:
    executed: bool
    reason: str
    pan: float
    tilt: float
    zoom: float


def validate_onvif_endpoint(endpoint_url: str) -> str:
    """Restrict ONVIF SOAP control endpoints to private/local camera subnets (zero SSRF)."""
    parsed = urlparse(endpoint_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid ONVIF endpoint URL: {endpoint_url!r}")
    host = parsed.hostname.lower()
    if host == "localhost":
        return endpoint_url
    try:
        addr = ipaddress.ip_address(host)
        allowed = (
            addr.is_loopback
            or addr in ipaddress.ip_network("10.0.0.0/8")
            or addr in ipaddress.ip_network("172.16.0.0/12")
            or addr in ipaddress.ip_network("192.168.0.0/16")
        )
        if allowed and not addr.is_link_local:
            return endpoint_url
    except ValueError:
        pass
    raise ValueError(f"ONVIF endpoint blocked (external or metadata IP prohibited): {endpoint_url!r}")


def build_ws_username_token_header(
    username: str,
    password: str,
    *,
    nonce: bytes | None = None,
    created: str | None = None,
) -> str:
    """Construct XML-escaped WS-Security UsernameToken PasswordDigest SOAP header."""
    raw_nonce = nonce if nonce is not None else os.urandom(16)
    created_str = created or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_bytes = hashlib.sha1(raw_nonce + created_str.encode("utf-8") + password.encode("utf-8")).digest()
    digest_b64 = base64.b64encode(digest_bytes).decode("ascii")
    nonce_b64 = base64.b64encode(raw_nonce).decode("ascii")
    return (
        '<wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
        'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{escape(username)}</wsse:Username>"
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f"{escape(digest_b64)}</wsse:Password>"
        '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f"{escape(nonce_b64)}</wsse:Nonce>"
        f"<wsu:Created>{escape(created_str)}</wsu:Created>"
        "</wsse:UsernameToken>"
        "</wsse:Security>"
    )


def build_absolute_move_soap(
    profile_token: str,
    pan: float,
    tilt: float,
    zoom: float,
    *,
    auth_header: str = "",
) -> str:
    """Build ONVIF ``tptz:AbsoluteMove`` SOAP 1.2 envelope."""
    p = max(-1.0, min(1.0, float(pan)))
    t = max(-1.0, min(1.0, float(tilt)))
    z = max(0.0, min(1.0, float(zoom)))
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" '
        'xmlns:tt="http://www.onvif.org/ver10/schema">'
        f"<s:Header>{auth_header}</s:Header>"
        "<s:Body>"
        "<tptz:AbsoluteMove>"
        f"<tptz:ProfileToken>{escape(profile_token)}</tptz:ProfileToken>"
        "<tptz:Position>"
        f'<tt:PanTilt x="{p:.4f}" y="{t:.4f}" space="http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace"/>'
        f'<tt:Zoom x="{z:.4f}" space="http://www.onvif.org/ver10/tptz/ZoomSpaces/PositionGenericSpace"/>'
        "</tptz:Position>"
        "</tptz:AbsoluteMove>"
        "</s:Body>"
        "</s:Envelope>"
    )


class PTZSlewArbitrator:
    """Priority-arbitrated & rate-limited ONVIF PTZ controller avoiding motor hunting."""

    def __init__(
        self,
        *,
        operator_hold_s: float = 30.0,
        min_slew_interval_s: float = 2.0,
        transport: Callable[[str, str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.operator_hold_s = max(1.0, float(operator_hold_s))
        self.min_slew_interval_s = max(0.5, float(min_slew_interval_s))
        self._transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._last_slew: dict[int, float] = {}
        self._manual_until: dict[int, float] = {}
        self._active_priority: dict[int, int] = {}

    def request_slew(
        self,
        *,
        camera_id: int,
        endpoint_url: str,
        profile_token: str,
        pan: float,
        tilt: float,
        zoom: float,
        priority: int = PRIORITY_THERMAL,
        username: str = "",
        password: str = "",
    ) -> SlewDecision:
        cam = int(camera_id)
        validate_onvif_endpoint(endpoint_url)
        now = float(self._clock())

        with self._lock:
            manual_exp = self._manual_until.get(cam, -1.0)
            if priority < PRIORITY_MANUAL and now < manual_exp:
                return SlewDecision(False, "manual_hold_active", pan, tilt, zoom)

            last_at = self._last_slew.get(cam, -1e9)
            cur_prio = self._active_priority.get(cam, PRIORITY_IDLE)
            if priority <= cur_prio and priority < PRIORITY_MANUAL and (now - last_at) < self.min_slew_interval_s:
                return SlewDecision(False, "rate_limited", pan, tilt, zoom)

            self._last_slew[cam] = now
            self._active_priority[cam] = priority
            if priority >= PRIORITY_MANUAL:
                self._manual_until[cam] = now + self.operator_hold_s

        auth_hdr = build_ws_username_token_header(username, password) if username else ""
        envelope = build_absolute_move_soap(profile_token, pan, tilt, zoom, auth_header=auth_hdr)

        if self._transport is not None:
            self._transport(endpoint_url, envelope)
        else:  # pragma: no cover - live hardware transport
            import httpx

            with httpx.Client(
                timeout=3.0,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = client.post(
                    endpoint_url,
                    content=envelope.encode("utf-8"),
                    headers={"Content-Type": "application/soap+xml; charset=utf-8"},
                )
                response.raise_for_status()

        return SlewDecision(True, "executed", pan, tilt, zoom)
