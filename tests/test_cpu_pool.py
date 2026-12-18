"""Tests for Sentinel OrderedCameraWorkerPool CPU post-inference offloading."""

from __future__ import annotations

import threading
import time

from sentinel.inference.cpu_pool import OrderedCameraWorkerPool


def test_per_camera_strict_ordering_and_cross_camera_parallelism():
    pool = OrderedCameraWorkerPool(max_workers=4, max_pending_per_camera=8)
    cam1_order: list[int] = []
    cam_active = 0
    max_concurrent = 0
    lock = threading.Lock()

    def make_task(cam: int, seq: int, delay_s: float):
        def _run():
            nonlocal cam_active, max_concurrent
            with lock:
                cam_active += 1
                max_concurrent = max(max_concurrent, cam_active)
            time.sleep(delay_s)
            if cam == 1:
                cam1_order.append(seq)
            with lock:
                cam_active -= 1

        return _run

    t0 = time.perf_counter()
    for seq in range(4):
        pool.submit(1, make_task(1, seq, 0.015))
    for cam in (2, 3, 4):
        pool.submit(cam, make_task(cam, 0, 0.06))
    assert pool.flush_all(timeout=5.0) is True
    elapsed = time.perf_counter() - t0
    pool.shutdown()

    assert cam1_order == [0, 1, 2, 3]
    assert max_concurrent >= 2
    assert elapsed < 0.22  # parallel multi-camera execution
    assert pool.stats()["errors"] == 0


def test_stale_drop_and_flush_camera():
    pool = OrderedCameraWorkerPool(max_workers=2, max_pending_per_camera=1)
    started = threading.Event()
    release = threading.Event()
    ran: list[int] = []

    def blocker():
        started.set()
        release.wait(timeout=2.0)
        ran.append(0)

    pool.submit(1, blocker)
    assert started.wait(timeout=1.0)
    pool.submit(1, lambda: ran.append(1))
    pool.submit(1, lambda: ran.append(2))  # supersedes 1 cleanly
    release.set()
    assert pool.flush_camera(1, timeout=2.0) is True
    st = pool.stats()
    pool.shutdown()

    assert ran == [0, 2]
    assert st["dropped_stale"] == 1
    assert st["completed"] == 2
