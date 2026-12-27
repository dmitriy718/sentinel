"""Process-aware GPU worker pause/resume coordinator backed by Redis.

Replaces local-only VRAM suspension with a cross-process drain/ACK protocol so
exclusive high-VRAM workloads (such as Incident Triage Edge VLM on 8 GB GPUs)
never pretend live GPU memory is free while inference or face workers are still
executing CUDA kernels:

* Live workers register themselves under ``sentinel:gpu:workers:{gpu_uuid}``
  with independent per-worker expiration timestamps in
  ``sentinel:gpu:workers:{gpu_uuid}:exp``.
* An exclusive requester publishes a pause request at
  ``sentinel:gpu:pause:{gpu_uuid}`` and waits up to ``deadline_s`` for EVERY
  registered live worker (excluding the requester) to drain its CUDA stream and
  write ``sentinel:gpu:pause_ack:{gpu_uuid}:{request_id}:{worker_id}``.
* **Fail-closed:** if ANY registered live worker fails to ACK before
  ``deadline_s``, the pause request is cleared and :class:`GPUPauseTimeoutError`
  (a :class:`VRAMAllocationError` subclass) is raised naming the unacked
  workers.
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from sentinel.gpu_runtime.vram_ledger import VRAMAllocationError

logger = logging.getLogger("sentinel.gpu_runtime.coordinator")


def _watch_error_types() -> tuple[type[BaseException], ...]:
    try:
        from redis.exceptions import WatchError  # noqa: PLC0415

        return (WatchError,)
    except Exception:
        return ()

GPU_WORKERS_KEY = "sentinel:gpu:workers:{gpu_uuid}"
GPU_WORKERS_EXP_KEY = "sentinel:gpu:workers:{gpu_uuid}:exp"
GPU_PAUSE_KEY = "sentinel:gpu:pause:{gpu_uuid}"
GPU_PAUSE_ACK_KEY = "sentinel:gpu:pause_ack:{gpu_uuid}:{request_id}:{worker_id}"

DEFAULT_WORKER_TTL_S = 30.0
DEFAULT_PAUSE_DEADLINE_S = 5.0
DEFAULT_PAUSE_POLL_INTERVAL_S = 0.05
DEFAULT_PAUSE_GRANT_TTL_S = 60.0
DEFAULT_ACK_TTL_S = 120.0


class GPUPauseTimeoutError(VRAMAllocationError):
    """Raised when one or more live GPU workers fail to drain/ACK a pause request."""

    def __init__(
        self,
        message: str,
        *,
        request_id: str,
        unacked_workers: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.request_id = str(request_id)
        self.unacked_workers = tuple(unacked_workers)


@dataclass(frozen=True)
class RegisteredGPUWorker:
    """Live GPU worker entry tracked in Redis with independent TTL."""

    worker_id: str
    role: str
    pid: int
    hostname: str
    registered_at: float
    last_heartbeat_at: float
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PauseGrant:
    """Verified cross-process pause grant after every live worker has drained."""

    request_id: str
    gpu_uuid: str
    requester: str
    reason: str
    granted_at: float
    expires_at: float
    acked_workers: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _decode_str(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _sync_cuda_best_effort(device_index: int | None = None) -> bool:
    """Synchronize CUDA stream when PyTorch CUDA is active; return whether synced."""
    try:
        import torch  # noqa: PLC0415

        if torch.cuda.is_available():
            if device_index is None:
                torch.cuda.synchronize()
            else:
                torch.cuda.synchronize(int(device_index))
            return True
    except Exception:
        logger.debug("CUDA sync skipped during pause drain", exc_info=True)
    return False


class GPUWorkerCoordinator:
    """Redis-backed process-aware GPU worker registry and pause/resume gate."""

    def __init__(
        self,
        redis_client: Any,
        gpu_uuid: str = "gpu-0",
        *,
        clock: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        device_index: int | None = None,
    ) -> None:
        self.redis = redis_client
        self.gpu_uuid = str(gpu_uuid or "gpu-0")
        self._clock = clock
        self._sleep = sleep_fn
        self._device_index = device_index

    @property
    def workers_key(self) -> str:
        return GPU_WORKERS_KEY.format(gpu_uuid=self.gpu_uuid)

    @property
    def workers_exp_key(self) -> str:
        return GPU_WORKERS_EXP_KEY.format(gpu_uuid=self.gpu_uuid)

    @property
    def pause_key(self) -> str:
        return GPU_PAUSE_KEY.format(gpu_uuid=self.gpu_uuid)

    def ack_key(self, request_id: str, worker_id: str) -> str:
        return GPU_PAUSE_ACK_KEY.format(
            gpu_uuid=self.gpu_uuid,
            request_id=request_id,
            worker_id=worker_id,
        )

    # ── worker registration & liveness ───────────────────────────────────

    def register_worker(
        self,
        worker_id: str,
        role: str,
        *,
        pid: int | None = None,
        ttl_s: float = DEFAULT_WORKER_TTL_S,
        now: float | None = None,
    ) -> RegisteredGPUWorker:
        """Register a live GPU worker with an independent lease expiration."""
        wid = str(worker_id or "").strip()
        if not wid:
            raise ValueError("worker_id must be non-empty")
        if float(ttl_s) <= 0:
            raise ValueError("ttl_s must be positive")
        current = float(self._clock() if now is None else now)
        expires_at = current + float(ttl_s)
        entry = RegisteredGPUWorker(
            worker_id=wid,
            role=str(role or "worker").strip() or "worker",
            pid=os.getpid() if pid is None else int(pid),
            hostname=socket.gethostname(),
            registered_at=current,
            last_heartbeat_at=current,
            expires_at=expires_at,
        )
        if self.redis is not None:
            pipe = self.redis.pipeline()
            pipe.hset(self.workers_key, wid, json.dumps(entry.to_dict(), separators=(",", ":")))
            pipe.zadd(self.workers_exp_key, {wid: expires_at})
            pipe.execute()
        return entry

    def heartbeat_worker(
        self,
        worker_id: str,
        *,
        role: str | None = None,
        pid: int | None = None,
        ttl_s: float = DEFAULT_WORKER_TTL_S,
        now: float | None = None,
    ) -> RegisteredGPUWorker:
        """Extend ONLY this worker's independent expiration timestamp."""
        wid = str(worker_id or "").strip()
        if not wid:
            raise ValueError("worker_id must be non-empty")
        if float(ttl_s) <= 0:
            raise ValueError("ttl_s must be positive")
        current = float(self._clock() if now is None else now)
        expires_at = current + float(ttl_s)

        existing: dict[str, Any] = {}
        if self.redis is not None:
            raw = self.redis.hget(self.workers_key, wid)
            if raw:
                try:
                    parsed = json.loads(_decode_str(raw))
                    if isinstance(parsed, dict):
                        existing = parsed
                except (TypeError, ValueError):
                    existing = {}

        entry = RegisteredGPUWorker(
            worker_id=wid,
            role=str(role or existing.get("role") or "worker"),
            pid=int(pid if pid is not None else existing.get("pid", os.getpid())),
            hostname=str(existing.get("hostname") or socket.gethostname()),
            registered_at=float(existing.get("registered_at", current)),
            last_heartbeat_at=current,
            expires_at=expires_at,
        )
        if self.redis is not None:
            pipe = self.redis.pipeline()
            pipe.hset(self.workers_key, wid, json.dumps(entry.to_dict(), separators=(",", ":")))
            pipe.zadd(self.workers_exp_key, {wid: expires_at})
            pipe.execute()
        return entry

    def unregister_worker(self, worker_id: str) -> bool:
        """Remove a worker cleanly on shutdown."""
        wid = str(worker_id or "").strip()
        if not wid or self.redis is None:
            return False
        pipe = self.redis.pipeline()
        pipe.hdel(self.workers_key, wid)
        pipe.zrem(self.workers_exp_key, wid)
        results = pipe.execute()
        return bool(results and int(results[0]) > 0)

    def prune_expired_workers(self, *, now: float | None = None) -> int:
        """Atomically prune workers whose independent lease expired."""
        if self.redis is None:
            return 0
        current = float(self._clock() if now is None else now)
        for _attempt in range(8):
            try:
                with self.redis.pipeline() as pipe:
                    pipe.watch(self.workers_key, self.workers_exp_key)
                    expired = pipe.zrangebyscore(self.workers_exp_key, "-inf", current) or []
                    if not expired:
                        pipe.unwatch()
                        return 0
                    pipe.multi()
                    pipe.hdel(self.workers_key, *expired)
                    pipe.zrem(self.workers_exp_key, *expired)
                    pipe.execute()
                    return len(expired)
            except _watch_error_types():
                if _attempt == 7:
                    raise
        return 0

    def list_live_workers(
        self,
        *,
        exclude_worker_id: str | None = None,
        now: float | None = None,
    ) -> list[RegisteredGPUWorker]:
        """Prune expired entries and return all currently live workers."""
        if self.redis is None:
            return []
        current = float(self._clock() if now is None else now)
        self.prune_expired_workers(now=current)

        raw_workers = self.redis.hgetall(self.workers_key) or {}
        raw_exp = self.redis.zrange(self.workers_exp_key, 0, -1, withscores=True) or []
        exp_map = {_decode_str(member): float(score) for member, score in raw_exp}

        workers: list[RegisteredGPUWorker] = []
        for raw_wid, raw_meta in raw_workers.items():
            wid = _decode_str(raw_wid)
            if exclude_worker_id and wid == exclude_worker_id:
                continue
            exp_ts = exp_map.get(wid)
            try:
                meta = json.loads(_decode_str(raw_meta))
                if not isinstance(meta, dict):
                    meta = {}
            except (TypeError, ValueError):
                meta = {}
            effective_exp = float(exp_ts if exp_ts is not None else meta.get("expires_at", 0.0))
            if effective_exp <= current:
                continue
            workers.append(
                RegisteredGPUWorker(
                    worker_id=wid,
                    role=str(meta.get("role", "worker")),
                    pid=int(meta.get("pid", 0)),
                    hostname=str(meta.get("hostname", "")),
                    registered_at=float(meta.get("registered_at", 0.0)),
                    last_heartbeat_at=float(meta.get("last_heartbeat_at", 0.0)),
                    expires_at=effective_exp,
                )
            )
        workers.sort(key=lambda w: w.worker_id)
        return workers

    # ── pause / drain / ACK / resume protocol ────────────────────────────

    def active_pause_request(self, *, now: float | None = None) -> dict[str, Any] | None:
        """Return the currently active pause request dict, or None if absent/expired."""
        if self.redis is None:
            return None
        raw = self.redis.get(self.pause_key)
        if not raw:
            return None
        try:
            payload = json.loads(_decode_str(raw))
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict) or not payload.get("request_id"):
            return None
        current = float(self._clock() if now is None else now)
        expires_at = float(payload.get("expires_at", 0.0))
        if expires_at <= current:
            return None
        return payload

    def request_pause(
        self,
        request_id: str,
        *,
        reason: str,
        requester: str,
        deadline_s: float = DEFAULT_PAUSE_DEADLINE_S,
        poll_interval_s: float = DEFAULT_PAUSE_POLL_INTERVAL_S,
        grant_ttl_s: float = DEFAULT_PAUSE_GRANT_TTL_S,
    ) -> PauseGrant:
        """Request all live GPU workers to drain and ACK before granting exclusivity.

        Fails closed: if ANY registered live worker fails to ACK before
        ``deadline_s``, clears the pause request and raises
        :class:`GPUPauseTimeoutError` naming the unacked workers.
        """
        if self.redis is None:
            raise VRAMAllocationError(
                "GPUWorkerCoordinator requires a live Redis client for cross-process GPU pause"
            )
        req_id = str(request_id or "").strip()
        req_by = str(requester or "").strip()
        if not req_id:
            raise ValueError("request_id must be non-empty")
        if not req_by:
            raise ValueError("requester must be non-empty")
        if float(deadline_s) < 0:
            raise ValueError("deadline_s must be non-negative")

        started = float(self._clock())
        deadline_at = started + float(deadline_s)
        pause_ttl = max(float(grant_ttl_s), float(deadline_s) + 10.0)
        pause_expires_at = started + pause_ttl
        payload = {
            "request_id": req_id,
            "gpu_uuid": self.gpu_uuid,
            "requester": req_by,
            "reason": str(reason or "exclusive_gpu_work")[:200],
            "requested_at": started,
            "expires_at": pause_expires_at,
        }
        serialized = json.dumps(payload, separators=(",", ":"))
        redis_ex = max(1, int(math.ceil(pause_ttl)))

        # Atomically claim pause slot so concurrent exclusive callers cannot collide.
        for _attempt in range(8):
            try:
                with self.redis.pipeline() as pipe:
                    pipe.watch(self.pause_key)
                    raw_existing = pipe.get(self.pause_key)
                    if raw_existing:
                        try:
                            existing = json.loads(_decode_str(raw_existing))
                        except (TypeError, ValueError):
                            existing = None
                        if (
                            isinstance(existing, dict)
                            and existing.get("request_id") != req_id
                            and float(existing.get("expires_at", 0.0)) > started
                        ):
                            pipe.unwatch()
                            raise VRAMAllocationError(
                                f"GPU {self.gpu_uuid} pause already active for "
                                f"request {existing.get('request_id')!r} "
                                f"(requester={existing.get('requester')!r})"
                            )
                    pipe.multi()
                    pipe.set(self.pause_key, serialized, ex=redis_ex)
                    pipe.execute()
                    break
            except VRAMAllocationError:
                raise
            except _watch_error_types():
                if _attempt == 7:
                    raise

        live_workers = self.list_live_workers(exclude_worker_id=req_by, now=started)
        target_ids = {w.worker_id for w in live_workers}
        acked: dict[str, dict[str, Any]] = {}

        while True:
            missing = target_ids - set(acked)
            for wid in sorted(missing):
                raw_ack = self.redis.get(self.ack_key(req_id, wid))
                if not raw_ack:
                    continue
                try:
                    ack_data = json.loads(_decode_str(raw_ack))
                    if isinstance(ack_data, dict):
                        acked[wid] = ack_data
                except (TypeError, ValueError):
                    continue

            if len(acked) == len(target_ids):
                return PauseGrant(
                    request_id=req_id,
                    gpu_uuid=self.gpu_uuid,
                    requester=req_by,
                    reason=payload["reason"],
                    granted_at=float(self._clock()),
                    expires_at=pause_expires_at,
                    acked_workers=acked,
                )

            now = float(self._clock())
            if now >= deadline_at:
                break
            remaining = deadline_at - now
            self._sleep(min(float(poll_interval_s), max(0.001, remaining)))

        # Fail closed: clear pause request so other workers are not left wedged.
        self.release_pause(req_id)
        unacked = tuple(sorted(target_ids - set(acked)))
        raise GPUPauseTimeoutError(
            f"GPU pause request {req_id!r} on {self.gpu_uuid} timed out after "
            f"{float(deadline_s):.2f}s waiting for live worker ACK(s): {', '.join(unacked)}",
            request_id=req_id,
            unacked_workers=unacked,
        )

    def ack_pause_if_requested(
        self,
        worker_id: str,
        *,
        drain_fn: Callable[[], None] | None = None,
        ack_ttl_s: float = DEFAULT_ACK_TTL_S,
    ) -> bool:
        """Poll for an active pause request; drain GPU work, write ACK, and return True while paused."""
        if self.redis is None:
            return False
        wid = str(worker_id or "").strip()
        if not wid:
            return False

        req = self.active_pause_request()
        if req is None:
            return False
        if req.get("requester") == wid:
            return False

        req_id = str(req["request_id"])
        key = self.ack_key(req_id, wid)
        if not self.redis.get(key):
            if drain_fn is not None:
                drain_fn()
            cuda_synced = _sync_cuda_best_effort(self._device_index)
            ack_payload = {
                "worker_id": wid,
                "request_id": req_id,
                "drained_at": float(self._clock()),
                "pid": os.getpid(),
                "cuda_synced": cuda_synced,
            }
            self.redis.set(
                key,
                json.dumps(ack_payload, separators=(",", ":")),
                ex=max(1, int(math.ceil(float(ack_ttl_s)))),
            )
        return True

    def release_pause(self, request_id: str) -> bool:
        """Clear ``sentinel:gpu:pause:{gpu_uuid}`` if held by ``request_id`` so workers resume."""
        if self.redis is None:
            return False
        req_id = str(request_id or "").strip()
        if not req_id:
            return False
        for _attempt in range(8):
            try:
                with self.redis.pipeline() as pipe:
                    pipe.watch(self.pause_key)
                    raw = pipe.get(self.pause_key)
                    if not raw:
                        pipe.unwatch()
                        return False
                    try:
                        parsed = json.loads(_decode_str(raw))
                    except (TypeError, ValueError):
                        pipe.unwatch()
                        logger.warning(
                            "Refusing to delete corrupt GPU pause payload at %s",
                            self.pause_key,
                        )
                        return False
                    if not isinstance(parsed, dict) or parsed.get("request_id") != req_id:
                        pipe.unwatch()
                        return False
                    pipe.multi()
                    pipe.delete(self.pause_key)
                    res = pipe.execute()
                    return bool(res and int(res[0]) > 0)
            except _watch_error_types():
                if _attempt == 7:
                    raise
        return False
