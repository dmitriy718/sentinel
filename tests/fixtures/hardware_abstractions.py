"""Deterministic hardware test abstractions for CI and offline integration testing.

Provides reusable, zero-hardware-dependency implementations of Sentinel's hardware
and external-runtime interfaces:

- :class:`MockNVMLProbe` — deterministic NVML GPU telemetry returning
  :class:`~sentinel.gpu_runtime.nvml_governor.GPUMetricsSnapshot` with on-demand
  VRAM/temperature/power/availability mutation for drift & thermal testing.
- :class:`MockCameraStreamSource` — deterministic frame source yielding
  :class:`~sentinel.inference.zero_copy_decode.CapturedGPUFrame` and raw BGR
  frames with monotonic PTS and controllable stream drops/EOF.
- :class:`DeterministicTPM2Mock` — :class:`~sentinel.provenance.key_vault.TPM2Backend`
  implementation enforcing SHA-256 PCR ``(0, 7)`` seal/unseal policies and
  deterministic failure on PCR mutation.
- :class:`LoopbackVLMSidecarServer` — ephemeral-port ``127.0.0.1:0``
  :class:`http.server.ThreadingHTTPServer` context manager for local HTTP VLM
  integration tests.
- :class:`HILMultiModalScenarioRunner` — deterministic timestamped hardware-in-loop
  sensor replay runner for :class:`~sentinel.sensors.fusion.MultiModalFusionEngine`.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import numpy as np

from sentinel.gpu_runtime.nvml_governor import GPUMetricsSnapshot
from sentinel.inference.zero_copy_decode import CapturedGPUFrame, DecodeTransferStats
from sentinel.provenance.key_vault import DEFAULT_TPM_PCRS, TPM2Backend
from sentinel.sensors.fusion import (
    FusedEvent,
    MultiModalFusionEngine,
    SensorObservation,
    evaluate_fusion_quality,
)

DEFAULT_HIL_FIXTURE_PATH = Path(__file__).resolve().parent / "multimodal_hil_replay.json"


# ---------------------------------------------------------------------------
# 1. MockNVMLProbe
# ---------------------------------------------------------------------------


@dataclass
class MockNVMLProbe:
    """Deterministic NVML hardware probe returning ``GPUMetricsSnapshot``.

    Callable as ``probe(device_index=0)`` so it plugs directly into
    ``VRAMLedger.reconcile_with_nvml(probe_fn=probe)`` and
    ``NVMLThermalGovernor(..., probe_fn=probe)``.
    """

    vram_total_mb: float = 8151.0
    vram_used_mb: float = 1200.0
    temp_c: float = 48.0
    power_w: float = 24.0
    source: str = "pynvml"
    available: bool = True
    call_count: int = field(default=0, init=False)
    history: list[GPUMetricsSnapshot] = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def snapshot(self) -> GPUMetricsSnapshot:
        with self._lock:
            if not self.available:
                return GPUMetricsSnapshot(
                    temp_c=None,
                    power_w=None,
                    vram_used_mb=None,
                    vram_total_mb=None,
                    source="unavailable",
                )
            return GPUMetricsSnapshot(
                temp_c=float(self.temp_c),
                power_w=float(self.power_w),
                vram_used_mb=float(self.vram_used_mb),
                vram_total_mb=float(self.vram_total_mb),
                source=str(self.source),
            )

    def probe(self, _device_index: int = 0) -> GPUMetricsSnapshot:
        snap = self.snapshot()
        with self._lock:
            self.call_count += 1
            self.history.append(snap)
        return snap

    def __call__(self, device_index: int = 0) -> GPUMetricsSnapshot:
        return self.probe(device_index)

    def set_vram_used_mb(self, vram_used_mb: float) -> None:
        with self._lock:
            self.vram_used_mb = float(vram_used_mb)

    def add_vram_mb(self, delta_mb: float) -> float:
        with self._lock:
            self.vram_used_mb = max(0.0, float(self.vram_used_mb) + float(delta_mb))
            return self.vram_used_mb

    def set_temp_c(self, temp_c: float) -> None:
        with self._lock:
            self.temp_c = float(temp_c)

    def set_power_w(self, power_w: float) -> None:
        with self._lock:
            self.power_w = float(power_w)

    def set_available(self, available: bool) -> None:
        with self._lock:
            self.available = bool(available)


# ---------------------------------------------------------------------------
# 2. MockCameraStreamSource
# ---------------------------------------------------------------------------


def make_deterministic_bgr_frames(
    count: int = 5,
    *,
    width: int = 64,
    height: int = 48,
) -> list[np.ndarray]:
    """Generate deterministic uint8 BGR frames with distinct per-frame luminance."""
    frames: list[np.ndarray] = []
    for idx in range(count):
        base_val = int((30 + idx * 35) % 256)
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        frame[:, :, 0] = base_val
        frame[:, :, 1] = (base_val + 40) % 256
        frame[:, :, 2] = (base_val + 80) % 256
        # Stamp deterministic frame index marker in top-left 4x4 block.
        frame[0:4, 0:4, 0] = idx % 256
        frames.append(frame)
    return frames


class MockCameraStreamSource:
    """Deterministic camera stream yielding ``CapturedGPUFrame`` or BGR arrays."""

    def __init__(
        self,
        frames: Sequence[np.ndarray],
        fps: float = 15.0,
        *,
        start_ts: float = 1_700_000_000.0,
        backend_used: str = "ffmpeg_pinned",
        attach_annexb_packets: Sequence[list[bytes]] | None = None,
    ) -> None:
        if fps <= 0.0:
            raise ValueError(f"fps must be positive, got {fps!r}")
        self._frames: list[np.ndarray] = [np.asarray(f, dtype=np.uint8).copy() for f in frames]
        self.fps = float(fps)
        self._frame_interval_s = 1.0 / self.fps
        self._start_ts = float(start_ts)
        self._backend_used = str(backend_used)
        self._annexb_packets = (
            [list(pkts) for pkts in attach_annexb_packets]
            if attach_annexb_packets is not None
            else None
        )
        self._index = 0
        self._seq = 0
        self._open = True
        self._pending_drops = 0
        self.transfer_stats = DecodeTransferStats(
            backend_selected=self._backend_used,
            decode_mode="host_copy_fallback",
            zero_copy_active=False,
        )

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def frame_count(self) -> int:
        return len(self._frames)

    def reset(self) -> None:
        self._index = 0
        self._seq = 0
        self._open = True
        self._pending_drops = 0

    def inject_drop(self, count: int = 1) -> None:
        """Cause the next ``count`` reads to return ``None`` (transient drop)."""
        self._pending_drops += max(0, int(count))

    def close(self) -> None:
        self._open = False

    def __enter__(self) -> MockCameraStreamSource:
        self._open = True
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def next_frame(self, *, loop: bool = False) -> CapturedGPUFrame | None:
        if not self._open or not self._frames:
            return None
        if self._pending_drops > 0:
            self._pending_drops -= 1
            return None
        if self._index >= len(self._frames):
            if not loop:
                return None
            self._index = 0

        idx = self._index
        self._index += 1
        self._seq += 1

        ts = self._start_ts + (self._seq - 1) * self._frame_interval_s
        pts_ns = int(round((self._seq - 1) * self._frame_interval_s * 1_000_000_000))
        packets = (
            list(self._annexb_packets[idx % len(self._annexb_packets)])
            if self._annexb_packets
            else []
        )
        return CapturedGPUFrame(
            frame=self._frames[idx].copy(),
            seq=self._seq,
            ts=ts,
            monotonic_pts_ns=pts_ns,
            annexb_packets=packets,
            backend_used=self._backend_used,
            transfer_stats=self.transfer_stats,
        )

    def next_bgr(self, *, loop: bool = False) -> np.ndarray | None:
        captured = self.next_frame(loop=loop)
        if captured is None:
            return None
        return captured.ensure_cpu_bgr()

    def iter_frames(self, *, loop: bool = False, limit: int | None = None) -> Iterator[CapturedGPUFrame]:
        emitted = 0
        while self._open:
            if limit is not None and emitted >= limit:
                break
            frame = self.next_frame(loop=loop)
            if frame is None:
                if self._pending_drops > 0:
                    continue
                break
            emitted += 1
            yield frame


# ---------------------------------------------------------------------------
# 3. DeterministicTPM2Mock
# ---------------------------------------------------------------------------


def _default_pcr_values() -> dict[int, bytes]:
    return {
        0: hashlib.sha256(b"sentinel-tpm2-pcr0-uefi-firmware-v1").digest(),
        7: hashlib.sha256(b"sentinel-tpm2-pcr7-secure-boot-policy-v1").digest(),
    }


class DeterministicTPM2Mock:
    """Deterministic ``TPM2Backend`` enforcing SHA-256 PCR ``(0, 7)`` seal/unseal."""

    def __init__(
        self,
        pcr_values: Mapping[int, bytes] | None = None,
        *,
        srk_secret: bytes | None = None,
    ) -> None:
        initial = _default_pcr_values() if pcr_values is None else {
            int(k): bytes(v) for k, v in pcr_values.items()
        }
        self._pcrs: dict[int, bytes] = initial
        self._srk_secret: bytes = (
            bytes(srk_secret)
            if srk_secret is not None
            else hashlib.sha256(b"sentinel-deterministic-tpm2-srk-seed-v1").digest()
        )
        self.seal_calls: int = 0
        self.unseal_calls: int = 0
        self._nonce_counter: int = 0

    @property
    def pcr_values(self) -> dict[int, bytes]:
        return dict(self._pcrs)

    def get_pcr(self, pcr_index: int) -> bytes:
        return self._pcrs.get(int(pcr_index), b"\x00" * 32)

    def set_pcr(self, pcr_index: int, digest: bytes) -> None:
        self._pcrs[int(pcr_index)] = bytes(digest)

    def extend_pcr(self, pcr_index: int, measurement: bytes) -> bytes:
        idx = int(pcr_index)
        current = self._pcrs.get(idx, b"\x00" * 32)
        updated = hashlib.sha256(current + bytes(measurement)).digest()
        self._pcrs[idx] = updated
        return updated

    def _policy_digest(self, pcr_indices: tuple[int, ...]) -> bytes:
        h = hashlib.sha256()
        for idx in sorted(int(i) for i in pcr_indices):
            h.update(f"pcr:{idx}:".encode("ascii"))
            h.update(self.get_pcr(idx))
        return h.digest()

    def seal(
        self,
        secret: bytes,
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> dict[str, Any]:
        self.seal_calls += 1
        self._nonce_counter += 1
        policy_digest = self._policy_digest(pcr_indices)
        seal_key = hashlib.sha256(self._srk_secret + policy_digest).digest()
        nonce = hashlib.sha256(
            f"tpm2-nonce:{self._nonce_counter}:".encode("ascii") + policy_digest + aad
        ).digest()[:12]
        ct = AESGCM(seal_key).encrypt(nonce, bytes(secret), policy_digest + bytes(aad))
        return {
            "pcr_bank": "sha256",
            "pcr_indices": [int(i) for i in pcr_indices],
            "policy_digest_hex": policy_digest.hex(),
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "private_b64": base64.b64encode(ct).decode("ascii"),
        }

    def unseal(
        self,
        blob: dict[str, Any],
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> bytes:
        self.unseal_calls += 1
        expected_policy = bytes.fromhex(str(blob["policy_digest_hex"]))
        current_policy = self._policy_digest(pcr_indices)
        if not hmac.compare_digest(current_policy, expected_policy):
            raise RuntimeError(
                f"TPM2_RC_POLICY_FAIL: PCR {tuple(pcr_indices)} digest mismatch "
                f"(sealed={expected_policy.hex()[:16]} current={current_policy.hex()[:16]})"
            )
        seal_key = hashlib.sha256(self._srk_secret + current_policy).digest()
        nonce = base64.b64decode(blob["nonce_b64"])
        ct = base64.b64decode(blob["private_b64"])
        return AESGCM(seal_key).decrypt(nonce, ct, current_policy + bytes(aad))


assert issubclass(DeterministicTPM2Mock, TPM2Backend)


# ---------------------------------------------------------------------------
# 4. LoopbackVLMSidecarServer
# ---------------------------------------------------------------------------


def _default_vlm_response(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    frame_count = len(payload.get("images") or payload.get("frames") or [])
    return (
        200,
        {
            "summary": f"Observed {frame_count} frame(s) with no escalation indicators.",
            "severity": "medium",
            "confidence": 0.84,
            "recommended_action": "review_clip",
        },
    )


class LoopbackVLMSidecarServer:
    """Context manager running an ephemeral-port ``127.0.0.1:0`` HTTP VLM sidecar."""

    def __init__(
        self,
        response_fn: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
        *,
        path: str = "/v1/triage",
    ) -> None:
        self._response_fn = response_fn or _default_vlm_response
        self._path = path if path.startswith("/") else f"/{path}"
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("LoopbackVLMSidecarServer is not running")
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.base_url}{self._path}"

    def start(self) -> LoopbackVLMSidecarServer:
        if self._server is not None:
            return self
        parent = self

        class _VLMHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.rstrip("/") == "/health":
                    body = json.dumps({"status": "ok"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    payload = {"_raw": raw.decode("utf-8", errors="replace")}
                with parent._lock:
                    parent.requests.append(
                        {
                            "path": self.path,
                            "headers": dict(self.headers.items()),
                            "payload": payload,
                        }
                    )
                status_code, body_obj = parent._response_fn(payload)
                encoded = json.dumps(body_obj).encode("utf-8")
                self.send_response(int(status_code))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _VLMHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> LoopbackVLMSidecarServer:
        return self.start()

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# 5. HILMultiModalScenarioRunner
# ---------------------------------------------------------------------------


class HILMultiModalScenarioRunner:
    """Loads deterministic timestamped sensor replay fixtures for ``MultiModalFusionEngine``."""

    def __init__(self, fixture_data: Mapping[str, Any]) -> None:
        self._fixture: dict[str, Any] = dict(fixture_data)
        defaults = dict(self._fixture.get("engine_defaults") or {})
        self.max_skew_s: float = float(defaults.get("max_skew_s", 2.0))
        self.stale_after_s: float = float(defaults.get("stale_after_s", 15.0))
        self.trigger_threshold: float = float(defaults.get("trigger_threshold", 0.65))
        self.trials: list[dict[str, Any]] = [
            dict(t) for t in (self._fixture.get("trials") or [])
        ]

    @classmethod
    def from_json(cls, path: Path | str) -> HILMultiModalScenarioRunner:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data)

    @classmethod
    def from_default_fixture(cls) -> HILMultiModalScenarioRunner:
        return cls.from_json(DEFAULT_HIL_FIXTURE_PATH)

    def list_trial_ids(self) -> list[str]:
        return [str(t["trial_id"]) for t in self.trials]

    def run_trial(
        self,
        trial_id: str,
        *,
        engine: MultiModalFusionEngine | None = None,
    ) -> tuple[FusedEvent, dict[str, Any]]:
        trial = next((t for t in self.trials if t.get("trial_id") == trial_id), None)
        if trial is None:
            raise KeyError(f"Unknown HIL trial_id: {trial_id!r}")

        obs_list = [
            SensorObservation(
                tenant_id=int(trial["tenant_id"]),
                camera_id=int(trial["camera_id"]),
                sensor_id=str(obs["sensor_id"]),
                modality=obs["modality"],
                monotonic_ts=float(obs["monotonic_ts"]),
                confidence=float(obs["confidence"]),
                event_type=str(obs.get("event_type", "anomaly")),
                payload=dict(obs.get("payload") or {}),
            )
            for obs in (trial.get("observations") or [])
        ]
        now_ts = max((o.monotonic_ts for o in obs_list), default=100.0)
        fusion_engine = engine or MultiModalFusionEngine(
            max_skew_s=self.max_skew_s,
            stale_after_s=self.stale_after_s,
            trigger_threshold=self.trigger_threshold,
            clock=lambda: now_ts,
        )
        tenant_id = int(trial["tenant_id"])
        camera_id = int(trial["camera_id"])
        for reg in trial.get("registered_sensors") or []:
            fusion_engine.register_sensor(
                tenant_id=tenant_id,
                camera_id=camera_id,
                sensor_id=str(reg["sensor_id"]),
                modality=reg["modality"],
                calibrated=bool(reg.get("calibrated", True)),
                last_seen_ts=reg.get("last_seen_ts"),
                offline=bool(reg.get("offline", False)),
            )
        if trial.get("radar_only_privacy"):
            fusion_engine.set_radar_only_privacy(tenant_id, camera_id, True)

        fused = fusion_engine.fuse(
            tenant_id=tenant_id,
            camera_id=camera_id,
            observations=obs_list,
        )
        return fused, trial

    def run_all(self) -> dict[str, Any]:
        metrics = evaluate_fusion_quality(
            self.trials,
            max_skew_s=self.max_skew_s,
            stale_after_s=self.stale_after_s,
            trigger_threshold=self.trigger_threshold,
        )
        events: dict[str, FusedEvent] = {}
        for trial in self.trials:
            tid = str(trial["trial_id"])
            fused, _ = self.run_trial(tid)
            events[tid] = fused
        return {
            "metrics": metrics,
            "events": events,
        }


__all__ = [
    "DEFAULT_HIL_FIXTURE_PATH",
    "DeterministicTPM2Mock",
    "HILMultiModalScenarioRunner",
    "LoopbackVLMSidecarServer",
    "MockCameraStreamSource",
    "MockNVMLProbe",
    "make_deterministic_bgr_frames",
]
