"""Deterministic 8 GB VRAM Ledger and Hardware P2 Biometric Buffer Zeroization.

Partitions an 8 GB class NVIDIA GPU (such as the RTX 5060) or Jetson Orin deterministically at
process initialization so PyTorch and ONNX Runtime CUDA arenas never fragment
into one another or trigger periodic ``torch.cuda.empty_cache()`` global sync
stalls:

* ``yolo_pytorch``      : 2,048 MB (1,344 MB on 8 GB Jetson)
* ``rtmpose_ort``       :   448 MB (320 MB on 8 GB Jetson)
* ``face_ort_p2``       :   384 MB (288 MB on 8 GB Jetson)
* ``risk_forensic_ort`` :   768 MB (384 MB on 8 GB Jetson)
* ``media_codecs``      :   384 MB (256 MB on 8 GB Jetson)
* ``plugin_sandbox``    :   384 MB (192 MB on 8 GB Jetson)
* CUDA Context & Guard  : >= 3,291 MB on 7,707 MB dGPU (3,776 MB on 8,192 MB)

Privacy invariant (P2): Biometric ROI scratch buffers are bound to per-camera
compliance gates. Whenever a camera's gate closes,
all registered P2 buffers for that camera are immediately zeroed on-device via
``tensor.zero_()`` (``cudaMemsetAsync``) and stream-synchronized, emitting a
cryptographically hashed :class:`ZeroizationReceipt` with ``p2_face_kernels=0``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

logger = logging.getLogger("sentinel.gpu_runtime.vram_ledger")

LEDGER_REDIS_KEY = "sentinel:gpu_runtime:ledger"
LEDGER_REDIS_TTL_S = 15
SENTINEL_GPU_RESERVATION_KEY = "sentinel:gpu:ledger:{gpu_uuid}"
SENTINEL_GPU_LEASE_TTL_S = 60

NOMINAL_TOTAL_VRAM_MB = 8192
MIN_8GB_GUARD_HEADROOM_MB = 2400
MIN_VIABLE_VRAM_MB = 2048
MIN_VLM_CORESIDENT_TOTAL_MB = 14000

SLOT_YOLO_PYTORCH = "yolo_pytorch"
SLOT_RTMPOSE_ORT = "rtmpose_ort"
SLOT_FACE_ORT_P2 = "face_ort_p2"
SLOT_RISK_FORENSIC_ORT = "risk_forensic_ort"
SLOT_MEDIA_CODECS = "media_codecs"
SLOT_PLUGIN_SANDBOX = "plugin_sandbox"

NOMINAL_SLOT_CAPS_MB: dict[str, int] = {
    SLOT_YOLO_PYTORCH: 2048,
    SLOT_RTMPOSE_ORT: 448,
    SLOT_FACE_ORT_P2: 384,
    SLOT_RISK_FORENSIC_ORT: 768,
    SLOT_MEDIA_CODECS: 384,
    SLOT_PLUGIN_SANDBOX: 384,
}
NOMINAL_WORKLOAD_SUM_MB = sum(NOMINAL_SLOT_CAPS_MB.values())  # 4,416 MB

JETSON_8GB_SLOT_CAPS_MB: dict[str, int] = {
    SLOT_YOLO_PYTORCH: 1344,
    SLOT_RTMPOSE_ORT: 320,
    SLOT_FACE_ORT_P2: 288,
    SLOT_RISK_FORENSIC_ORT: 384,
    SLOT_MEDIA_CODECS: 256,
    SLOT_PLUGIN_SANDBOX: 192,
}
JETSON_8GB_WORKLOAD_SUM_MB = sum(JETSON_8GB_SLOT_CAPS_MB.values())  # 2,784 MB


class VRAMAllocationError(RuntimeError):
    """Raised when a requested reservation exceeds deterministic VRAM caps."""


@dataclass
class VRAMSlot:
    """One deterministic memory partition in the VRAM ledger."""

    name: str
    cap_mb: int
    allocations: dict[str, int] = field(default_factory=dict)

    @property
    def allocated_mb(self) -> int:
        return int(sum(self.allocations.values()))

    @property
    def free_mb(self) -> int:
        return max(0, int(self.cap_mb) - self.allocated_mb)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "cap_mb": int(self.cap_mb),
            "allocated_mb": self.allocated_mb,
            "free_mb": self.free_mb,
            "allocations": dict(self.allocations),
        }


@dataclass(frozen=True)
class ZeroizationReceipt:
    """Verifiable audit receipt emitted when P2 biometric scratch memory is wiped."""

    camera_id: int
    buffers_zeroed: int
    bytes_zeroed: int
    p2_face_kernels: int
    stream_synced: bool
    verified_zero: bool
    reason: str
    ts: float
    receipt_hash: str


def _compute_partition_caps(
    total_memory_mb: int,
    *,
    is_jetson: bool = False,
) -> tuple[dict[str, int], int]:
    """Compute slot caps and CUDA Context & Guard headroom for ``total_memory_mb``."""
    total_mb = int(total_memory_mb)
    if total_mb < MIN_VIABLE_VRAM_MB:
        raise VRAMAllocationError(
            f"GPU total memory {total_mb} MB is below minimum viable {MIN_VIABLE_VRAM_MB} MB"
        )
    if is_jetson and total_mb <= 9216:
        if total_mb >= JETSON_8GB_WORKLOAD_SUM_MB + 1024:
            caps = dict(JETSON_8GB_SLOT_CAPS_MB)
            return caps, total_mb - JETSON_8GB_WORKLOAD_SUM_MB
        scale = max(1024, total_mb - 1024) / float(JETSON_8GB_WORKLOAD_SUM_MB)
        caps = {
            slot: max(64, int(cap * scale))
            for slot, cap in JETSON_8GB_SLOT_CAPS_MB.items()
        }
        return caps, max(0, total_mb - sum(caps.values()))

    # Physical 8 GB RTX 5060 cards report 7,707..8,192 MB usable after VBIOS/bar carveout.
    if total_mb >= NOMINAL_WORKLOAD_SUM_MB + MIN_8GB_GUARD_HEADROOM_MB:
        caps = dict(NOMINAL_SLOT_CAPS_MB)
        guard_mb = total_mb - NOMINAL_WORKLOAD_SUM_MB
        return caps, guard_mb

    # Smaller discrete GPUs (< 6,816 MB): preserve the >= 29.3% guard ratio cleanly.
    guard_ratio = MIN_8GB_GUARD_HEADROOM_MB / float(NOMINAL_TOTAL_VRAM_MB)
    target_guard = max(512, int(round(total_mb * guard_ratio)))
    available_for_slots = max(1024, total_mb - target_guard)
    scale = available_for_slots / float(NOMINAL_WORKLOAD_SUM_MB)
    caps = {
        slot: max(64, int(cap * scale))
        for slot, cap in NOMINAL_SLOT_CAPS_MB.items()
    }
    guard_mb = max(0, total_mb - sum(caps.values()))
    return caps, guard_mb


def _buffer_nbytes(buf: Any) -> int:
    if hasattr(buf, "numel") and hasattr(buf, "element_size"):
        return int(buf.numel()) * int(buf.element_size())
    if hasattr(buf, "nbytes"):
        return int(buf.nbytes)
    if isinstance(buf, (bytearray, memoryview, bytes)):
        return len(buf)
    return 0


def _zero_and_verify_buffer(buf: Any) -> tuple[int, bool, bool]:
    """Zero ``buf`` in-place and return ``(nbytes, is_cuda, verified_zero)``."""
    nbytes = _buffer_nbytes(buf)
    is_cuda = bool(getattr(buf, "is_cuda", False))
    if hasattr(buf, "zero_") and callable(buf.zero_):
        buf.zero_()
        # Verify zero bytes without keeping biometric values.
        if hasattr(buf, "abs") and hasattr(buf, "sum"):
            total = float(buf.abs().sum().item())
            return nbytes, is_cuda, (total == 0.0)
        return nbytes, is_cuda, True
    if hasattr(buf, "fill") and callable(buf.fill):
        buf.fill(0)
        import numpy as np  # noqa: PLC0415

        return nbytes, False, not bool(np.any(buf))
    if isinstance(buf, bytearray):
        for idx in range(len(buf)):
            buf[idx] = 0
        return nbytes, False, all(b == 0 for b in buf)
    if isinstance(buf, memoryview) and not buf.readonly:
        buf[:] = b"\x00" * len(buf)
        return nbytes, False, all(b == 0 for b in buf.tobytes())
    raise TypeError(f"Unsupported P2 scratch buffer type: {type(buf).__name__}")


class VRAMLedger:
    """Thread-safe deterministic GPU memory ledger and P2 biometric zeroizer."""

    def __init__(
        self,
        total_memory_mb: int = NOMINAL_TOTAL_VRAM_MB,
        *,
        device_index: int = 0,
        is_jetson: bool = False,
        apply_hardware_caps: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.total_memory_mb = int(total_memory_mb)
        self.device_index = int(device_index)
        self.is_jetson = bool(is_jetson)
        self._clock = clock
        self._lock = threading.RLock()

        caps, guard_mb = _compute_partition_caps(
            self.total_memory_mb,
            is_jetson=self.is_jetson,
        )
        self.guard_headroom_mb = int(guard_mb)
        self._slots: dict[str, VRAMSlot] = {
            name: VRAMSlot(name=name, cap_mb=cap)
            for name, cap in caps.items()
        }
        self._vlm_allocations: dict[str, int] = {}
        self.pytorch_memory_fraction: float | None = None

        # P2 biometric gate & buffer tracking (fail-closed by default).
        self._p2_gates: dict[int, bool] = {}
        self._p2_buffers: dict[int, dict[str, Any]] = {}
        self._p2_face_kernels: dict[int, int] = {}
        self._p2_zeroizations_total = 0
        self._receipts: deque[ZeroizationReceipt] = deque(maxlen=128)

        if apply_hardware_caps:
            self.apply_pytorch_memory_cap()

    @classmethod
    def from_detected_gpu(
        cls,
        device_index: int = 0,
        *,
        is_jetson: bool | None = None,
        apply_hardware_caps: bool = True,
        default_total_mb: int = NOMINAL_TOTAL_VRAM_MB,
    ) -> "VRAMLedger":
        """Construct a ledger sized to physical CUDA VRAM when a GPU is active."""
        total_mb = default_total_mb
        detected_jetson = (
            os.path.exists("/etc/nv_tegra_release") if is_jetson is None else bool(is_jetson)
        )
        try:
            import torch  # noqa: PLC0415

            if torch.cuda.is_available() and device_index < torch.cuda.device_count():
                props = torch.cuda.get_device_properties(device_index)
                detected = int(props.total_memory // (1024 * 1024))
                if detected >= MIN_VIABLE_VRAM_MB:
                    total_mb = detected
        except Exception:
            logger.debug("Using nominal VRAM ledger size %d MB", total_mb, exc_info=True)
        return cls(
            total_memory_mb=total_mb,
            device_index=device_index,
            is_jetson=detected_jetson,
            apply_hardware_caps=apply_hardware_caps,
        )

    # ── slot queries & reservations ──────────────────────────────────────

    def slot(self, name: str) -> VRAMSlot:
        with self._lock:
            if name not in self._slots:
                raise KeyError(f"Unknown VRAM ledger slot: {name!r}")
            return self._slots[name]

    def slot_cap_mb(self, name: str) -> int:
        return self.slot(name).cap_mb

    @property
    def allocated_mb(self) -> int:
        with self._lock:
            slot_sum = int(sum(s.allocated_mb for s in self._slots.values()))
            return slot_sum + int(sum(self._vlm_allocations.values()))

    @property
    def max_allocatable_mb(self) -> int:
        return int(self.total_memory_mb - self.guard_headroom_mb)

    def apply_pytorch_memory_cap(self) -> float | None:
        """Apply ``torch.cuda.set_per_process_memory_fraction`` for the YOLO/PyTorch slot."""
        yolo_cap = self.slot_cap_mb(SLOT_YOLO_PYTORCH)
        fraction = min(0.90, float(yolo_cap) / float(self.total_memory_mb))
        try:
            import torch  # noqa: PLC0415

            if torch.cuda.is_available() and hasattr(
                torch.cuda, "set_per_process_memory_fraction"
            ):
                torch.cuda.set_per_process_memory_fraction(fraction, self.device_index)
                self.pytorch_memory_fraction = round(fraction, 6)
                return self.pytorch_memory_fraction
        except Exception:
            logger.debug("Could not apply PyTorch CUDA memory fraction", exc_info=True)
        return None

    def ort_provider_options(
        self,
        slot: str,
        *,
        limit_mb: int | None = None,
    ) -> dict[str, str]:
        """Return deterministic ORT ``CUDAExecutionProvider`` options for ``slot``."""
        with self._lock:
            target = self.slot(slot)
            effective_mb = int(target.cap_mb if limit_mb is None else limit_mb)
            if effective_mb <= 0:
                raise VRAMAllocationError(f"ORT memory limit for {slot!r} must be positive")
            if effective_mb > target.cap_mb:
                raise VRAMAllocationError(
                    f"Requested {effective_mb} MB for ORT slot {slot!r} exceeds cap {target.cap_mb} MB"
                )
            slot_bytes = effective_mb * 1024 * 1024
            return {
                "device_id": str(self.device_index),
                "gpu_mem_limit": str(slot_bytes),
                "arena_extend_strategy": "kSameAsRequested",
            }

    def reserve(self, slot: str, tag: str, mb: int) -> int:
        """Deterministically reserve ``mb`` inside ``slot`` under ``tag``."""
        requested = int(mb)
        if requested <= 0:
            raise VRAMAllocationError(f"Reservation for {slot}:{tag} must be > 0 MB (got {mb})")
        if not tag or not str(tag).strip():
            raise VRAMAllocationError("Reservation tag must be non-empty")

        with self._lock:
            target = self.slot(slot)
            existing = target.allocations.get(tag, 0)
            new_slot_total = target.allocated_mb - existing + requested
            if new_slot_total > target.cap_mb:
                raise VRAMAllocationError(
                    f"VRAM ledger slot {slot!r} exhausted: requested {requested} MB for {tag!r} "
                    f"(would reach {new_slot_total}/{target.cap_mb} MB)"
                )
            new_global_total = self.allocated_mb - existing + requested
            if new_global_total > self.max_allocatable_mb:
                raise VRAMAllocationError(
                    f"Global VRAM budget exhausted: {new_global_total} MB > "
                    f"{self.max_allocatable_mb} MB (guard headroom {self.guard_headroom_mb} MB)"
                )
            target.allocations[tag] = requested
            return requested

    # Alias for callers expecting allocate()
    allocate = reserve

    def release(self, slot: str, tag: str) -> int:
        """Release a prior reservation; returns freed MB (0 if absent)."""
        with self._lock:
            target = self.slot(slot)
            return int(target.allocations.pop(tag, 0))

    def coordinate_redis_slot(
        self,
        redis_client: Any,
        slot: str,
        tag: str,
        mb: int,
        *,
        gpu_uuid: str | None = None,
    ) -> int:
        """Coordinate a slot reservation across processes (`inference` + `faces`) via Redis."""
        requested = int(mb)
        if requested <= 0:
            raise VRAMAllocationError(f"Reservation for {slot}:{tag} must be > 0 MB")
        if not tag or not str(tag).strip():
            raise VRAMAllocationError("Reservation tag must be non-empty")
        if redis_client is None:
            return self.reserve(slot, tag, requested)

        key = SENTINEL_GPU_RESERVATION_KEY.format(
            gpu_uuid=gpu_uuid or f"gpu-{self.device_index}"
        )
        field = f"{slot}|{tag}"
        with self._lock:
            slot_cap = self.slot_cap_mb(slot)
            max_global = self.max_allocatable_mb
            for _attempt in range(8):
                try:
                    with redis_client.pipeline() as pipe:
                        pipe.watch(key)
                        raw_map = pipe.hgetall(key) or {}
                        slot_other = 0
                        global_other = 0
                        for raw_k, raw_v in raw_map.items():
                            k = raw_k.decode("utf-8") if isinstance(raw_k, bytes) else str(raw_k)
                            v = int(raw_v)
                            if k == field:
                                continue
                            global_other += v
                            k_slot = k.split("|", 1)[0]
                            if k_slot == slot:
                                slot_other += v
                        if slot_other + requested > slot_cap:
                            pipe.unwatch()
                            raise VRAMAllocationError(
                                f"Cross-process VRAM ledger slot {slot!r} exhausted: "
                                f"requested {requested} MB for {tag!r} "
                                f"(would reach {slot_other + requested}/{slot_cap} MB)"
                            )
                        if global_other + requested > max_global:
                            pipe.unwatch()
                            raise VRAMAllocationError(
                                f"Global cross-process VRAM budget exhausted: "
                                f"{global_other + requested} MB > {max_global} MB"
                            )
                        pipe.multi()
                        pipe.hset(key, field, requested)
                        pipe.expire(key, SENTINEL_GPU_LEASE_TTL_S)
                        pipe.execute()
                        self.reserve(slot, tag, requested)
                        return requested
                except VRAMAllocationError:
                    raise
                except Exception:
                    # Retry on WatchError race; let unexpected errors bubble after last attempt.
                    if _attempt == 7:
                        raise
            raise VRAMAllocationError(f"Failed to coordinate Redis VRAM lease for {field}")

    def release_redis_slot(
        self,
        redis_client: Any,
        slot: str,
        tag: str,
        *,
        gpu_uuid: str | None = None,
    ) -> int:
        """Release a cross-process Redis lease and local slot reservation."""
        freed = self.release(slot, tag)
        if redis_client is not None:
            key = SENTINEL_GPU_RESERVATION_KEY.format(
                gpu_uuid=gpu_uuid or f"gpu-{self.device_index}"
            )
            try:
                redis_client.hdel(key, f"{slot}|{tag}")
            except Exception:
                logger.debug("Could not remove Redis VRAM lease %s|%s", slot, tag, exc_info=True)
        return freed

    def allocate_vlm(
        self,
        tag: str,
        mb: int,
        *,
        suspend_mode: bool = False,
    ) -> int:
        """Reserve VRAM for Edge VLM (F4.07) honoring 8 GB exclusivity rules."""
        requested = int(mb)
        if requested <= 0:
            raise VRAMAllocationError(f"VLM reservation must be > 0 MB (got {mb})")
        with self._lock:
            yolo_active = self.slot(SLOT_YOLO_PYTORCH).allocated_mb > 0
            pose_active = self.slot(SLOT_RTMPOSE_ORT).allocated_mb > 0
            if self.total_memory_mb < MIN_VLM_CORESIDENT_TOTAL_MB:
                if yolo_active or pose_active or not suspend_mode:
                    raise VRAMAllocationError(
                        "Edge VLM co-residency is forbidden on <=8 GB GPUs while live YOLO/Pose "
                        "is active; enable Incident Triage Suspend Mode or >=14 GB GPU SKU"
                    )
                existing = self._vlm_allocations.get(tag, 0)
                non_vlm = int(sum(s.allocated_mb for s in self._slots.values()))
                vlm_other = int(sum(self._vlm_allocations.values())) - existing
                if non_vlm + vlm_other + requested > self.max_allocatable_mb:
                    raise VRAMAllocationError(
                        f"Suspended 8 GB VRAM budget exhausted: {non_vlm + vlm_other + requested} "
                        f"> {self.max_allocatable_mb} MB"
                    )
            else:
                existing = self._vlm_allocations.get(tag, 0)
                available = self.total_memory_mb - MIN_8GB_GUARD_HEADROOM_MB
                new_total = self.allocated_mb - existing + requested
                if new_total > available:
                    raise VRAMAllocationError(
                        f"VLM reservation {requested} MB exceeds >=14 GB available budget "
                        f"({new_total} > {available} MB)"
                    )
            self._vlm_allocations[tag] = requested
            return requested

    def release_vlm(self, tag: str) -> int:
        """Release an Edge VLM reservation."""
        with self._lock:
            return int(self._vlm_allocations.pop(tag, 0))

    # ── P2 biometric buffer lifecycle & hardware zeroization ─────────────

    def register_p2_buffer(self, camera_id: int, name: str, buffer: Any) -> None:
        """Register a camera's P2 biometric scratch tensor/buffer for gate-close wiping."""
        cam = int(camera_id)
        _buffer_nbytes(buffer)  # validate buffer inspection
        with self._lock:
            self._p2_buffers.setdefault(cam, {})[str(name)] = buffer
            self._p2_face_kernels.setdefault(cam, 0)
            self._p2_gates.setdefault(cam, False)

    def is_p2_gate_open(self, camera_id: int) -> bool:
        with self._lock:
            return bool(self._p2_gates.get(int(camera_id), False))

    def record_p2_kernel(self, camera_id: int, count: int = 1) -> int:
        """Record P2 biometric kernel launch; fails closed if camera gate is closed."""
        cam = int(camera_id)
        with self._lock:
            if not self._p2_gates.get(cam, False):
                self._p2_face_kernels[cam] = 0
                raise PermissionError(
                    f"P2 biometric kernel blocked on camera {cam}: compliance gate is closed"
                )
            self._p2_face_kernels[cam] = self._p2_face_kernels.get(cam, 0) + max(0, int(count))
            return self._p2_face_kernels[cam]

    def p2_face_kernels_for(self, camera_id: int) -> int:
        with self._lock:
            return int(self._p2_face_kernels.get(int(camera_id), 0))

    def total_p2_face_kernels(self) -> int:
        with self._lock:
            return int(sum(self._p2_face_kernels.values()))

    def on_face_gate_decision(
        self,
        camera_id: int,
        gate_open: bool,
        *,
        p2_stream: Any = None,
    ) -> ZeroizationReceipt | None:
        """Update camera face gate state; immediately zeroizes P2 buffers when closed."""
        cam = int(camera_id)
        is_open = bool(gate_open)
        with self._lock:
            was_open = self._p2_gates.get(cam)
            self._p2_gates[cam] = is_open
            if is_open:
                self._p2_face_kernels.setdefault(cam, 0)
                return None
            has_buffers = bool(self._p2_buffers.get(cam))
            had_kernels = self._p2_face_kernels.get(cam, 0) > 0
            if was_open or has_buffers or had_kernels or was_open is None:
                return self.zeroize_p2_camera(
                    cam,
                    reason="gate_transition_closed" if was_open else "gate_closed",
                    p2_stream=p2_stream,
                )
            self._p2_face_kernels[cam] = 0
            return None

    def zeroize_p2_camera(
        self,
        camera_id: int,
        *,
        reason: str = "gate_closed",
        p2_stream: Any = None,
    ) -> ZeroizationReceipt:
        """Invoke ``tensor.zero_()`` (``cudaMemsetAsync``) + stream sync on all P2 buffers."""
        cam = int(camera_id)
        with self._lock:
            self._p2_gates[cam] = False
            buffers = list(self._p2_buffers.get(cam, {}).values())
            bytes_zeroed = 0
            any_cuda = False
            all_verified = True

            stream_ctx = None
            if p2_stream is not None:
                try:
                    import torch  # noqa: PLC0415

                    if hasattr(torch.cuda, "stream") and hasattr(p2_stream, "cuda_stream"):
                        stream_ctx = torch.cuda.stream(p2_stream)
                except Exception:
                    stream_ctx = None

            if stream_ctx is not None:
                with stream_ctx:
                    for buf in buffers:
                        nb, is_cuda, ok = _zero_and_verify_buffer(buf)
                        bytes_zeroed += nb
                        any_cuda = any_cuda or is_cuda
                        all_verified = all_verified and ok
            else:
                for buf in buffers:
                    nb, is_cuda, ok = _zero_and_verify_buffer(buf)
                    bytes_zeroed += nb
                    any_cuda = any_cuda or is_cuda
                    all_verified = all_verified and ok

            stream_synced = False
            if p2_stream is not None and hasattr(p2_stream, "synchronize"):
                p2_stream.synchronize()
                stream_synced = True
            elif any_cuda:
                try:
                    import torch  # noqa: PLC0415

                    if torch.cuda.is_available():
                        torch.cuda.synchronize(self.device_index)
                        stream_synced = True
                except Exception:
                    logger.debug("CUDA stream sync skipped during P2 zeroization", exc_info=True)

            self._p2_face_kernels[cam] = 0
            self._p2_zeroizations_total += 1
            now = float(self._clock())
            digest_input = (
                f"cam={cam}|bufs={len(buffers)}|bytes={bytes_zeroed}|"
                f"kernels=0|verified={int(all_verified)}|reason={reason}|ts={now:.6f}|"
                f"seq={self._p2_zeroizations_total}"
            ).encode("utf-8")
            receipt = ZeroizationReceipt(
                camera_id=cam,
                buffers_zeroed=len(buffers),
                bytes_zeroed=bytes_zeroed,
                p2_face_kernels=0,
                stream_synced=stream_synced,
                verified_zero=all_verified,
                reason=str(reason)[:80],
                ts=now,
                receipt_hash=hashlib.sha256(digest_input).hexdigest(),
            )
            self._receipts.append(receipt)
            return receipt

    def unregister_p2_camera(
        self,
        camera_id: int,
        *,
        p2_stream: Any = None,
    ) -> ZeroizationReceipt:
        """Zeroize and drop a removed camera's P2 scratch buffers."""
        cam = int(camera_id)
        with self._lock:
            receipt = self.zeroize_p2_camera(cam, reason="camera_removed", p2_stream=p2_stream)
            self._p2_buffers.pop(cam, None)
            self._p2_gates.pop(cam, None)
            self._p2_face_kernels.pop(cam, None)
            return receipt

    def zeroize_all_p2(
        self,
        *,
        reason: str = "shutdown",
        p2_stream: Any = None,
    ) -> list[ZeroizationReceipt]:
        with self._lock:
            cam_ids = sorted(set(self._p2_buffers) | set(self._p2_gates))
            return [
                self.zeroize_p2_camera(cam, reason=reason, p2_stream=p2_stream)
                for cam in cam_ids
            ]

    def recent_receipts(self, limit: int = 16) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._receipts)[-max(1, int(limit)) :]
            return [asdict(r) for r in items]

    # ── telemetry & Redis publishing ─────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            open_cams = sorted(c for c, open_flag in self._p2_gates.items() if open_flag)
            return {
                "device_index": self.device_index,
                "total_memory_mb": self.total_memory_mb,
                "allocated_mb": self.allocated_mb,
                "max_allocatable_mb": self.max_allocatable_mb,
                "guard_headroom_mb": self.guard_headroom_mb,
                "pytorch_memory_fraction": self.pytorch_memory_fraction,
                "slots": {name: slot.to_dict() for name, slot in self._slots.items()},
                "p2_open_cameras": open_cams,
                "p2_face_kernels_total": self.total_p2_face_kernels(),
                "p2_face_kernels_by_camera": {
                    str(k): int(v) for k, v in sorted(self._p2_face_kernels.items())
                },
                "p2_zeroizations_total": self._p2_zeroizations_total,
                "recent_zeroization_receipts": self.recent_receipts(limit=8),
                "updated_at": float(self._clock()),
            }

    def publish(self, redis_client: Any) -> dict[str, Any]:
        """Publish ledger snapshot to ``sentinel:gpu_runtime:ledger`` (``EX=15``)."""
        snap = self.snapshot()
        if redis_client is not None:
            try:
                redis_client.set(LEDGER_REDIS_KEY, json.dumps(snap), ex=LEDGER_REDIS_TTL_S)
            except Exception:
                logger.debug("Could not publish VRAM ledger snapshot", exc_info=True)
        return snap


_default_ledger_lock = threading.Lock()
_default_ledger: VRAMLedger | None = None


def get_default_vram_ledger(device_index: int = 0) -> VRAMLedger:
    """Return the process-wide deterministic VRAM ledger singleton."""
    global _default_ledger
    with _default_ledger_lock:
        if _default_ledger is None:
            _default_ledger = VRAMLedger.from_detected_gpu(
                device_index=device_index,
                apply_hardware_caps=False,
            )
        return _default_ledger


def reset_default_vram_ledger(ledger: VRAMLedger | None = None) -> None:
    """Replace or reset the process-wide ledger singleton (for runtime init / tests)."""
    global _default_ledger
    with _default_ledger_lock:
        _default_ledger = ledger
