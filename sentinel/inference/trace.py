"""Live inference trace: a human-readable, per-camera log of what the models output.

The trace is *not* invented reasoning. Every line is emitted from a real step in the
inference pipeline (detector output, tracker changes, rule evaluation, alert
decisions). It carries metadata only -- no pixels -- and is kept in a capped Redis
stream (``sentinel:trace:{camera_id}``) that expires when inference stops.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

TRACE_KEY_PREFIX = "sentinel:trace:"
TRACE_MAXLEN = 500
TRACE_TTL_SECONDS = 3600
STAGES = ("system", "detect", "track", "rule", "alert", "face", "pattern", "tamper")


def trace_key(camera_id: int) -> str:
    return f"{TRACE_KEY_PREFIX}{int(camera_id)}"


class InferenceTrace:
    """Best-effort writer; tracing must never break or slow down inference."""

    def __init__(
        self,
        redis_client,
        camera_id: int,
        *,
        detect_interval: float = 0.5,
        idle_interval: float = 3.0,
        clock=time.monotonic,
    ) -> None:
        self._redis = redis_client
        self._key = trace_key(camera_id)
        self._detect_interval = detect_interval
        self._idle_interval = idle_interval
        self._clock = clock
        self._last_detect_at = float("-inf")
        self._last_signature: tuple | None = None
        self._last_expire_at = float("-inf")
        self._throttle: dict[str, float] = {}

    def emit_throttled(self, key: str, interval: float, stage: str, message: str, **data: Any) -> None:
        """Emit at most once per ``interval`` seconds for a given ``key``."""
        now = self._clock()
        if now - self._throttle.get(key, float("-inf")) < interval:
            return
        if len(self._throttle) > 512:
            self._throttle.clear()
        self._throttle[key] = now
        self.emit(stage, message, **data)

    def emit(self, stage: str, message: str, /, **data: Any) -> None:
        if stage not in STAGES:
            raise ValueError(f"unknown trace stage: {stage}")
        fields = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "stage": stage,
            "msg": message[:400],
        }
        if data:
            fields["data"] = json.dumps(data, default=str)[:2000]
        try:
            self._redis.xadd(self._key, fields, maxlen=TRACE_MAXLEN, approximate=True)
            now = self._clock()
            if now - self._last_expire_at >= 60:
                self._last_expire_at = now
                self._redis.expire(self._key, TRACE_TTL_SECONDS)
        except Exception:
            logger.debug("Inference trace write failed", exc_info=True)

    def detections(
        self,
        detections: list[tuple[str, float]],
        *,
        model: str,
        device: str,
        infer_ms: float | None,
        threshold: float,
    ) -> None:
        """Summarise one detector pass. Rate limited unless the scene changes."""
        counts = Counter(name for name, _ in detections)
        signature = tuple(sorted(counts.items()))
        now = self._clock()
        changed = signature != self._last_signature
        interval = self._detect_interval if detections else self._idle_interval
        if not changed and now - self._last_detect_at < interval:
            return
        self._last_detect_at = now
        self._last_signature = signature
        where = "GPU" if device.startswith("cuda") or device == "GPU" else device
        timing = f" · {infer_ms:.1f} ms {where}" if infer_ms is not None else f" · {where}"
        if not detections:
            self.emit(
                "detect",
                f"{model}: nothing above confidence {threshold:.2f}{timing}",
                model=model, device=device, infer_ms=infer_ms, objects=[],
            )
            return
        parts = []
        for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            confs = sorted((c for n, c in detections if n == name), reverse=True)
            shown = ", ".join(f"{c:.2f}" for c in confs[:3])
            more = "…" if len(confs) > 3 else ""
            parts.append(f"{count} {name} ({shown}{more})")
        self.emit(
            "detect",
            f"{model}: {'; '.join(parts)}{timing}",
            model=model,
            device=device,
            infer_ms=infer_ms,
            objects=[{"class": n, "confidence": round(c, 3)} for n, c in detections],
        )

    def gpu_bus(
        self,
        *,
        voi_lambda: float,
        bucket: int,
        vram_allocated_mb: int,
        vram_total_mb: int,
        p2_face_kernels: int = 0,
        p2_gate_open: bool = False,
        pose_iobind_ms: float | None = None,
        interval: float = 5.0,
    ) -> str:
        """Emit throttled ``system`` GPU tensor-bus / VoI / P2 zeroization telemetry."""
        msg = format_gpu_bus_trace(
            voi_lambda=voi_lambda,
            bucket=bucket,
            vram_allocated_mb=vram_allocated_mb,
            vram_total_mb=vram_total_mb,
            p2_face_kernels=p2_face_kernels,
            p2_gate_open=p2_gate_open,
            pose_iobind_ms=pose_iobind_ms,
        )
        self.emit_throttled(
            "gpu_bus",
            interval,
            "system",
            msg,
            voi_lambda=round(float(voi_lambda), 4),
            bucket=int(bucket),
            vram_allocated_mb=int(vram_allocated_mb),
            vram_total_mb=int(vram_total_mb),
            p2_face_kernels=int(p2_face_kernels),
            p2_gate_open=bool(p2_gate_open),
            pose_iobind_ms=round(float(pose_iobind_ms), 2) if pose_iobind_ms is not None else None,
        )
        return msg


def format_gpu_bus_trace(
    *,
    voi_lambda: float,
    bucket: int,
    vram_allocated_mb: int,
    vram_total_mb: int,
    p2_face_kernels: int = 0,
    p2_gate_open: bool = False,
    pose_iobind_ms: float | None = None,
) -> str:
    """Build operator-safe GPU runtime trace copy (zero banned words, zero pixels)."""
    gate_note = "gate open" if p2_gate_open else "gate closed"
    parts = [
        f"gpu_bus: VoI lambda={float(voi_lambda):.2f}",
        f"bucket={int(bucket)}",
    ]
    if pose_iobind_ms is not None:
        parts.append(f"pose_iobind={float(pose_iobind_ms):.1f}ms")
    parts.append(f"vram={int(vram_allocated_mb)}/{int(vram_total_mb)}MB")
    parts.append(f"p2_face_kernels={int(p2_face_kernels)} ({gate_note})")
    return " ".join(parts)


def read_trace(redis_client, camera_id: int, *, after: str | None, limit: int = 200) -> list[dict]:
    """Return trace entries newer than ``after`` (a stream id), oldest first."""
    key = trace_key(camera_id)
    limit = max(1, min(int(limit), TRACE_MAXLEN))
    if after:
        raw = redis_client.xrange(key, min=f"({after}", max="+", count=limit)
    else:
        raw = list(reversed(redis_client.xrevrange(key, max="+", min="-", count=limit)))
    entries = []
    for entry_id, fields in raw:
        decoded = {
            (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in fields.items()
        }
        data = None
        if decoded.get("data"):
            try:
                data = json.loads(decoded["data"])
            except ValueError:
                data = None
        entries.append(
            {
                "id": entry_id.decode() if isinstance(entry_id, bytes) else entry_id,
                "ts": decoded.get("ts"),
                "stage": decoded.get("stage", "system"),
                "message": decoded.get("msg", ""),
                "data": data,
            }
        )
    return entries
