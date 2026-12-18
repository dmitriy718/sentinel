"""Per-camera ordered CPU worker pool for non-neural post-inference offloading.

Decouples GPU batch dispatch (``scripts/run_all_pipelines.py``) from CPU-bound
post-processing (ByteTracker Kalman+IoU updates, zone geometry, kinematic pattern
features, SSIM optical tamper checks, trace/perception serialization, and alert
dispatch) across host CPU cores while preserving strict per-camera frame ordering.
Zero neural network inference happens inside this pool.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import threading
from typing import Any, Callable

logger = logging.getLogger("sentinel.inference.cpu_pool")


class OrderedCameraWorkerPool:
    """Thread pool guaranteeing per-camera FIFO order with bounded stale-frame drop."""

    def __init__(
        self,
        *,
        max_workers: int | None = None,
        max_pending_per_camera: int = 1,
    ) -> None:
        cpu_total = os.cpu_count() or 4
        if max_workers is None:
            max_workers = max(2, min(8, cpu_total // 2))
        self.max_workers = max(1, int(max_workers))
        self.max_pending_per_camera = max(1, int(max_pending_per_camera))
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="cpu-postinfer",
        )
        self._mu = threading.Lock()
        self._cond = threading.Condition(self._mu)
        self._queues: dict[int, deque[Callable[[], Any]]] = {}
        self._running: set[int] = set()
        self._shutdown = False
        self.submitted = 0
        self.completed = 0
        self.dropped_stale = 0
        self.errors = 0

    def submit(self, camera_id: int, fn: Callable[[], Any]) -> bool:
        """Queue ``fn`` for ``camera_id``. Drops older unstarted queued work if full."""
        cam_id = int(camera_id)
        with self._mu:
            if self._shutdown:
                return False
            self.submitted += 1
            q = self._queues.get(cam_id)
            if q is None:
                q = deque()
                self._queues[cam_id] = q
            while len(q) >= self.max_pending_per_camera:
                q.popleft()
                self.dropped_stale += 1
            q.append(fn)
            if cam_id not in self._running:
                self._running.add(cam_id)
                self._executor.submit(self._drain_camera, cam_id)
            return True

    def _drain_camera(self, cam_id: int) -> None:
        while True:
            with self._mu:
                q = self._queues.get(cam_id)
                if not q:
                    self._running.discard(cam_id)
                    self._cond.notify_all()
                    return
                task = q.popleft()
            try:
                task()
            except Exception:
                with self._mu:
                    self.errors += 1
                logger.exception("CPU post-inference task failed for camera %s", cam_id)
            else:
                with self._mu:
                    self.completed += 1

    def flush_camera(self, camera_id: int, timeout: float = 5.0) -> bool:
        """Wait until all queued and active tasks for ``camera_id`` finish."""
        cam_id = int(camera_id)
        with self._mu:
            def _done() -> bool:
                return cam_id not in self._running and not self._queues.get(cam_id)

            ok = self._cond.wait_for(_done, timeout=timeout)
            self._queues.pop(cam_id, None)
            return ok

    def flush_all(self, timeout: float = 10.0) -> bool:
        """Wait until all cameras finish queued and active tasks."""
        with self._mu:
            def _done() -> bool:
                return not self._running and all(not q for q in self._queues.values())

            return self._cond.wait_for(_done, timeout=timeout)

    def shutdown(self, *, wait: bool = True, timeout: float = 10.0) -> None:
        if wait:
            self.flush_all(timeout=timeout)
        with self._mu:
            self._shutdown = True
            self._queues.clear()
        self._executor.shutdown(wait=wait)

    def stats(self) -> dict[str, int]:
        with self._mu:
            pending = sum(len(q) for q in self._queues.values())
            active = len(self._running)
            return {
                "workers": self.max_workers,
                "active_cameras": active,
                "queued_tasks": pending,
                "submitted": self.submitted,
                "completed": self.completed,
                "dropped_stale": self.dropped_stale,
                "errors": self.errors,
            }
