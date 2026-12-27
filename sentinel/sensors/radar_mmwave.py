"""60 GHz mmWave FMCW radar adapter & ``radar_only_privacy`` enforcement (F4.09)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import ipaddress
import re
import threading
import time
from typing import Any
from urllib.parse import unquote, urlparse

from sentinel.services.quiet_coalescer import QuietCoalescer

_OPTICAL_KEYS = frozenset({"frame", "thumbnail", "thumbnail_path", "crop", "video", "snapshot", "face_id"})
_SERIAL_DEVICE_RE = re.compile(r"^serial:///dev/tty[A-Za-z0-9._-]+$")


def validate_radar_endpoint(uri: str) -> str:
    """Allow local serial/MQTT/UDP/TCP hardware endpoints only; block SSRF & public IPs."""
    raw = str(uri or "").strip()
    decoded = raw
    for _ in range(3):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in decoded):
        raise ValueError(f"Radar endpoint blocked (control characters prohibited): {uri!r}")
    if ".." in decoded or "\\" in decoded:
        raise ValueError(f"Radar endpoint blocked (path traversal prohibited): {uri!r}")
    if raw.startswith("serial://"):
        if _SERIAL_DEVICE_RE.fullmatch(raw) and _SERIAL_DEVICE_RE.fullmatch(decoded):
            return raw
        raise ValueError(f"Radar endpoint blocked (only /dev/tty* serial nodes allowed): {uri!r}")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in {"mqtt", "tcp", "udp", "ws"} or not parsed.hostname:
        raise ValueError(f"Radar endpoint blocked (unsupported or unsafe URI scheme): {uri!r}")
    host = parsed.hostname.lower()
    if host in {"localhost", "mqtt"}:
        return raw
    try:
        addr = ipaddress.ip_address(host)
        allowed = (
            addr.is_loopback
            or addr in ipaddress.ip_network("10.0.0.0/8")
            or addr in ipaddress.ip_network("172.16.0.0/12")
            or addr in ipaddress.ip_network("192.168.0.0/16")
        )
        if allowed and not addr.is_link_local:
            return raw
    except ValueError:
        pass
    raise ValueError(f"Radar endpoint blocked (external or metadata IP prohibited): {uri!r}")


def _scrub_optical(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _scrub_optical(v) for k, v in value.items() if k not in _OPTICAL_KEYS}
    if isinstance(value, list):
        return [_scrub_optical(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_optical(item) for item in value)
    return value


def sanitize_radar_alert_payload(payload: dict[str, Any], *, privacy_only: bool) -> dict[str, Any]:
    """Recursively strip any optical/image fields (including inside lists/dicts) when ``privacy_only`` is active."""
    if not privacy_only:
        return dict(payload)
    return _scrub_optical(payload)


@dataclass(frozen=True)
class RadarTarget:
    target_id: int
    range_m: float
    azimuth_deg: float
    velocity_mps: float
    snr_db: float
    z_height_m: float = 1.5
    elevation_deg: float = 0.0


@dataclass(frozen=True)
class RadarFrameResult:
    sensor_id: int
    target_count: int
    fall_confirmed: bool
    emit_alert: bool
    optical_capture_allowed: bool
    min_range_m: float | None


class RadarSensorAdapter:
    """Processes 60 GHz point-cloud clusters into calm, privacy-hardened fall/presence events."""

    def __init__(
        self,
        *,
        fall_hold_s: float = 1.5,
        cooldown_s: float = 60.0,
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._coalescer = coalescer or QuietCoalescer(
            hold_s=fall_hold_s, cooldown_s=cooldown_s, clock=clock
        )
        self._lock = threading.Lock()
        # (sensor_id, target_id) -> peak z height seen recently
        self._peak_z: dict[tuple[int, int], float] = {}

    def ingest_points(
        self,
        sensor_id: int,
        targets: Sequence[RadarTarget],
        *,
        privacy_only: bool = True,
        ts: float | None = None,
    ) -> RadarFrameResult:
        sid = int(sensor_id)
        now = float(self._clock() if ts is None else ts)
        fall_candidate = False
        min_range: float | None = None

        with self._lock:
            for tgt in targets:
                if min_range is None or tgt.range_m < min_range:
                    min_range = float(tgt.range_m)
                key = (sid, int(tgt.target_id))
                prev_peak = self._peak_z.setdefault(key, tgt.z_height_m)
                if tgt.z_height_m > prev_peak:
                    self._peak_z[key] = tgt.z_height_m
                    prev_peak = tgt.z_height_m
                drop_m = prev_peak - tgt.z_height_m
                if drop_m >= 0.75 and tgt.z_height_m <= 0.60 and abs(tgt.velocity_mps) <= 0.35:
                    fall_candidate = True

        decision = self._coalescer.evaluate(
            sid,
            "radar_fall",
            active=fall_candidate,
            ts=now,
            confidence=0.95 if fall_candidate else 0.0,
        )
        return RadarFrameResult(
            sensor_id=sid,
            target_count=len(targets),
            fall_confirmed=decision.confirmed,
            emit_alert=decision.emit,
            optical_capture_allowed=(not privacy_only),
            min_range_m=round(min_range, 3) if min_range is not None else None,
        )
