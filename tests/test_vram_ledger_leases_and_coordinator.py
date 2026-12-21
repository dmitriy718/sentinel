"""Rank 14 tests: per-owner GPU VRAM lease expiry (F-08), pause/drain coordinator (F-07) & NVML reconciliation."""

from __future__ import annotations

import json
import threading
import time

import fakeredis
import pytest

from sentinel.faces.service import FacesService
from sentinel.gpu_runtime import (
    GPU_PAUSE_ACK_KEY,
    GPU_PAUSE_KEY,
    GPUMetricsSnapshot,
    GPUPauseTimeoutError,
    GPUWorkerCoordinator,
    SENTINEL_GPU_RESERVATION_EXP_KEY,
    SENTINEL_GPU_RESERVATION_KEY,
    SENTINEL_GPU_RESERVATION_OWNERS_KEY,
    SLOT_FACE_ORT_P2,
    SLOT_RTMPOSE_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMAllocationError,
    VRAMLedger,
    reset_default_vram_ledger,
)


# ── F-08: Independent Per-Owner Redis Lease Expirations ───────────────────


def test_f08_crashed_owner_lease_expires_independently_while_live_owner_renews():
    r = fakeredis.FakeRedis()
    now = [100.0]

    ledger_a = VRAMLedger(
        total_memory_mb=8192,
        device_index=0,
        clock=lambda: now[0],
        owner_id="host-a:1001:aaaa1111",
    )
    ledger_b = VRAMLedger(
        total_memory_mb=8192,
        device_index=0,
        clock=lambda: now[0],
        owner_id="host-b:2002:bbbb2222",
    )
    ledger_c = VRAMLedger(
        total_memory_mb=8192,
        device_index=0,
        clock=lambda: now[0],
        owner_id="host-c:3003:cccc3333",
    )

    key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid="gpu-0")
    exp_key = SENTINEL_GPU_RESERVATION_EXP_KEY.format(gpu_uuid="gpu-0")
    owners_key = SENTINEL_GPU_RESERVATION_OWNERS_KEY.format(gpu_uuid="gpu-0")
    field_a = f"{SLOT_YOLO_PYTORCH}|worker_a:yolo"
    field_b = f"{SLOT_YOLO_PYTORCH}|worker_b:yolo"
    field_c = f"{SLOT_YOLO_PYTORCH}|worker_c:yolo"

    # t=100: A reserves 1500 MB (ttl=30 -> exp=130), B reserves 500 MB (ttl=30 -> exp=130)
    assert ledger_a.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_a:yolo", 1500, ttl_s=30.0) == 1500
    assert ledger_b.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_b:yolo", 500, ttl_s=30.0) == 500

    # Backward-compatible hash layout + companion ZSET & owners hash
    assert int(r.hget(key, field_a)) == 1500
    assert int(r.hget(key, field_b)) == 500
    assert r.zscore(exp_key, field_a) == pytest.approx(130.0)
    assert r.zscore(exp_key, field_b) == pytest.approx(130.0)
    assert r.hget(owners_key, field_a) == b"host-a:1001:aaaa1111"
    assert r.hget(owners_key, field_b) == b"host-b:2002:bbbb2222"

    # While both are live (2000/2048 MB), another 1500 MB admission is rejected
    now[0] = 110.0
    with pytest.raises(VRAMAllocationError, match="exhausted"):
        ledger_c.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_c:yolo", 1500, ttl_s=30.0)

    # t=120: Process A crashes (stops renewing). Process B renews ONLY its own leases -> exp=150.
    now[0] = 120.0
    renewed = ledger_b.renew_own_redis_leases(r, ttl_s=30.0)
    assert renewed == 1
    assert r.zscore(exp_key, field_b) == pytest.approx(150.0)
    # Process B MUST NOT extend Process A's lease expiration!
    assert r.zscore(exp_key, field_a) == pytest.approx(130.0)

    # t=135: Process A's 1500 MB lease is expired (130 <= 135), Process B's 500 MB is still live (150 > 135).
    # Admission check atomically prunes A's stale lease and admits C's 1500 MB!
    now[0] = 135.0
    assert ledger_c.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_c:yolo", 1500, ttl_s=30.0) == 1500

    assert r.hget(key, field_a) is None
    assert r.zscore(exp_key, field_a) is None
    assert r.hget(owners_key, field_a) is None
    assert int(r.hget(key, field_b)) == 500
    assert int(r.hget(key, field_c)) == 1500

    # read_redis_leases returns only live entries
    live = ledger_b.read_redis_leases(r)
    assert set(live.keys()) == {field_b, field_c}
    assert live[field_b]["owner_id"] == ledger_b.owner_id
    assert live[field_c]["owner_id"] == ledger_c.owner_id

    # release_redis_slot cleans hash, expiry ZSET, and owners map
    assert ledger_b.release_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_b:yolo") == 500
    assert r.hget(key, field_b) is None
    assert r.zscore(exp_key, field_b) is None
    assert r.hget(owners_key, field_b) is None


# ── F-07: Process-Aware GPU Pause / Drain / ACK / Resume Coordinator ──────


def test_f07_pause_drain_ack_exclusive_vlm_and_resume_with_live_workers():
    r = fakeredis.FakeRedis()
    gpu_uuid = "gpu-0"
    coordinator = GPUWorkerCoordinator(r, gpu_uuid=gpu_uuid)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.reserve(SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    ledger.reserve(SLOT_RTMPOSE_ORT, "rtmpose_main", 448)

    # Register two simulated live workers
    coordinator.register_worker("inference-1", role="inference", pid=1111, ttl_s=30.0)
    coordinator.register_worker("faces-2", role="faces", pid=2222, ttl_s=30.0)
    assert [w.worker_id for w in coordinator.list_live_workers()] == ["faces-2", "inference-1"]

    stop_event = threading.Event()
    drained_counts = {"inference-1": 0, "faces-2": 0}
    resumed_after_pause = {"inference-1": threading.Event(), "faces-2": threading.Event()}
    saw_pause = {"inference-1": False, "faces-2": False}

    def _worker_loop(worker_id: str) -> None:
        worker_coord = GPUWorkerCoordinator(r, gpu_uuid=gpu_uuid)

        def _drain() -> None:
            drained_counts[worker_id] += 1

        while not stop_event.is_set():
            paused = worker_coord.ack_pause_if_requested(worker_id, drain_fn=_drain)
            if paused:
                saw_pause[worker_id] = True
            elif saw_pause[worker_id]:
                resumed_after_pause[worker_id].set()
            time.sleep(0.01)

    threads = [
        threading.Thread(target=_worker_loop, args=("inference-1",), daemon=True),
        threading.Thread(target=_worker_loop, args=("faces-2",), daemon=True),
    ]
    for t in threads:
        t.start()

    try:
        # Before suspend: 8 GB ledger forbids co-resident VLM
        with pytest.raises(VRAMAllocationError, match="(?i)co-residency|suspend"):
            ledger.allocate_vlm("edge_vlm", 3200, suspend_mode=True)

        with ledger.suspend_for_exclusive(
            coordinator,
            requester="edge-vlm-triage",
            reason="incident_triage",
            deadline_s=2.0,
            poll_interval_s=0.01,
        ) as grant:
            assert set(grant.acked_workers.keys()) == {"inference-1", "faces-2"}
            assert drained_counts == {"inference-1": 1, "faces-2": 1}

            # Verify ACK keys carry drained_at, pid, cuda_synced
            for wid in ("inference-1", "faces-2"):
                raw_ack = r.get(
                    GPU_PAUSE_ACK_KEY.format(
                        gpu_uuid=gpu_uuid, request_id=grant.request_id, worker_id=wid
                    )
                )
                assert raw_ack is not None
                ack_obj = json.loads(raw_ack)
                assert isinstance(ack_obj["drained_at"], float)
                assert isinstance(ack_obj["pid"], int)
                assert isinstance(ack_obj["cuda_synced"], bool)

            # Live slots are suspended; exclusive VLM succeeds cleanly
            assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0
            assert ledger.slot(SLOT_RTMPOSE_ORT).allocated_mb == 0
            assert ledger.allocate_vlm("edge_vlm", 3200, suspend_mode=True) == 3200
            assert ledger.snapshot()["exclusive_suspend_active"] is True
            ledger.release_vlm("edge_vlm")

        # After exiting context: pause key cleared, reservations restored, both workers resume!
        assert r.get(GPU_PAUSE_KEY.format(gpu_uuid=gpu_uuid)) is None
        assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 2048
        assert ledger.slot(SLOT_RTMPOSE_ORT).allocated_mb == 448
        assert ledger.snapshot()["exclusive_suspend_active"] is False
        assert resumed_after_pause["inference-1"].wait(timeout=1.5)
        assert resumed_after_pause["faces-2"].wait(timeout=1.5)
    finally:
        stop_event.set()
        for t in threads:
            t.join(timeout=2.0)


def test_f07_fail_closed_timeout_preserves_live_reservations_and_clears_pause():
    r = fakeredis.FakeRedis()
    gpu_uuid = "gpu-0"
    now = [1000.0]

    def _advance(dt: float) -> None:
        now[0] += dt

    coordinator = GPUWorkerCoordinator(
        r,
        gpu_uuid=gpu_uuid,
        clock=lambda: now[0],
        sleep_fn=_advance,
    )

    # Register two workers; only worker-ok will ACK (worker-hung never ACKs!)
    coordinator.register_worker("worker-ok", role="inference", pid=101, ttl_s=60.0)
    coordinator.register_worker("worker-hung", role="faces", pid=202, ttl_s=60.0)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0, clock=lambda: now[0])
    ledger.reserve(SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    ledger.reserve(SLOT_RTMPOSE_ORT, "rtmpose_main", 448)

    # Pre-seed ACK for worker-ok only when request_id matches
    orig_sleep = coordinator._sleep

    def _ack_only_ok(dt: float) -> None:
        coordinator.ack_pause_if_requested("worker-ok")
        orig_sleep(dt)

    coordinator._sleep = _ack_only_ok

    with pytest.raises(GPUPauseTimeoutError) as exc_info:
        with ledger.suspend_for_exclusive(
            coordinator,
            requester="edge-vlm",
            reason="incident_triage",
            deadline_s=0.25,
            poll_interval_s=0.05,
        ):
            pytest.fail("Exclusive body must NEVER run when a live worker fails to ACK")

    err = exc_info.value
    assert isinstance(err, VRAMAllocationError)
    assert err.unacked_workers == ("worker-hung",)
    assert "worker-hung" in str(err)
    # Pause request MUST be cleared on timeout so live workers are not left wedged
    assert r.get(GPU_PAUSE_KEY.format(gpu_uuid=gpu_uuid)) is None
    # Live VRAM reservations MUST remain completely intact!
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 2048
    assert ledger.slot(SLOT_RTMPOSE_ORT).allocated_mb == 448
    assert ledger.snapshot()["exclusive_suspend_active"] is False

    # Passing coordinator=None must also fail closed
    with pytest.raises(VRAMAllocationError, match="GPUWorkerCoordinator"):
        with ledger.suspend_for_exclusive(
            None,
            requester="edge-vlm",
            reason="missing_coordinator",
        ):
            pass


def test_worker_registration_heartbeat_expiry_and_unregister():
    r = fakeredis.FakeRedis()
    now = [500.0]
    coord = GPUWorkerCoordinator(r, gpu_uuid="gpu-0", clock=lambda: now[0])

    coord.register_worker("inf-1", role="inference", pid=10, ttl_s=20.0)
    coord.register_worker("faces-1", role="faces", pid=20, ttl_s=20.0)

    now[0] = 515.0
    coord.heartbeat_worker("inf-1", ttl_s=20.0)  # inf-1 -> 535, faces-1 stays 520

    now[0] = 525.0
    live = coord.list_live_workers()
    assert [w.worker_id for w in live] == ["inf-1"]

    assert coord.unregister_worker("inf-1") is True
    assert coord.list_live_workers() == []


# ── NVML Reconciliation & /api/system/gpu/ledger ──────────────────────────


def test_nvml_reconciliation_normal_vs_leaked_vram_and_unavailable():
    now = [2000.0]
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0, clock=lambda: now[0])
    ledger.reserve(SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)

    # Normal usage: 120 MB CUDA context overhead (drift <= 512 MB warn threshold)
    normal = ledger.reconcile_with_nvml(
        probe_fn=lambda _idx: GPUMetricsSnapshot(
            temp_c=65.0,
            power_w=55.0,
            vram_used_mb=2168.0,
            vram_total_mb=8192.0,
            source="pynvml",
        ),
        device_index=0,
        drift_warn_mb=512,
    )
    assert normal["nvml_available"] is True
    assert normal["ledger_allocated_mb"] == 2048
    assert normal["nvml_used_mb"] == pytest.approx(2168.0)
    assert normal["drift_mb"] == pytest.approx(120.0)
    assert normal["untracked_vram_warning"] is False
    assert normal["reconciled_at"] == pytest.approx(2000.0)
    assert normal["owner_id"] == ledger.owner_id

    snap = ledger.snapshot()
    assert snap["nvml_reconciliation"] == normal

    # Leaked CUDA memory: 900 MB untracked drift (> 512 MB) triggers warning
    now[0] = 2005.0
    leaked = ledger.reconcile_with_nvml(
        probe_fn=lambda _idx: GPUMetricsSnapshot(
            temp_c=71.0,
            power_w=72.0,
            vram_used_mb=2948.0,
            vram_total_mb=8192.0,
            source="pynvml",
        ),
        device_index=0,
        drift_warn_mb=512,
    )
    assert leaked["nvml_available"] is True
    assert leaked["drift_mb"] == pytest.approx(900.0)
    assert leaked["untracked_vram_warning"] is True
    assert ledger.snapshot()["nvml_reconciliation"]["untracked_vram_warning"] is True

    # Host without NVML degrades cleanly
    now[0] = 2010.0
    unavailable = ledger.reconcile_with_nvml(
        probe_fn=lambda _idx: GPUMetricsSnapshot(
            temp_c=None,
            power_w=None,
            vram_used_mb=None,
            vram_total_mb=None,
            source="unavailable",
        ),
    )
    assert unavailable["nvml_available"] is False
    assert unavailable["drift_mb"] is None
    assert unavailable["untracked_vram_warning"] is False


@pytest.mark.asyncio
async def test_api_gpu_ledger_surfaces_nvml_reconciliation(platform_admin_clients, monkeypatch):
    from sentinel.api import gpu_runtime as gpu_api

    _plat_client, owner_client, _viewer = platform_admin_clients

    async def _no_redis(_key: str):
        return None

    monkeypatch.setattr(gpu_api, "_read_redis_json", _no_redis)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.reserve(SLOT_YOLO_PYTORCH, "yolo", 2048)
    ledger.reconcile_with_nvml(
        probe_fn=lambda _idx: GPUMetricsSnapshot(
            temp_c=68.0,
            power_w=60.0,
            vram_used_mb=2948.0,
            vram_total_mb=8192.0,
            source="pynvml",
        ),
        drift_warn_mb=512,
    )
    reset_default_vram_ledger(ledger)
    try:
        res = await owner_client.get("/api/system/gpu/ledger")
        assert res.status_code == 200
        body = res.json()
        rec = body["nvml_reconciliation"]
        assert rec["nvml_available"] is True
        assert rec["ledger_allocated_mb"] == 2048
        assert rec["nvml_used_mb"] == pytest.approx(2948.0)
        assert rec["drift_mb"] == pytest.approx(900.0)
        assert rec["untracked_vram_warning"] is True
    finally:
        reset_default_vram_ledger(None)


# ── Worker Hook Integration: FacesService pause ACK & lease renewal ───────


def test_faces_service_worker_hook_acks_pause_and_renews_own_leases():
    main_r = fakeredis.FakeRedis()
    trans_r = fakeredis.FakeRedis()
    now = [300.0]

    coord = GPUWorkerCoordinator(main_r, gpu_uuid="gpu-0", clock=lambda: now[0])
    ledger = VRAMLedger(
        total_memory_mb=8192,
        device_index=0,
        clock=lambda: now[0],
        owner_id="faces-host:42:face0001",
    )
    ledger.coordinate_redis_slot(main_r, SLOT_FACE_ORT_P2, "faces:sface_embed", 192, ttl_s=30.0)
    coord.register_worker("faces-worker-1", role="faces", pid=42, ttl_s=30.0)

    class _DummyEmbedder:
        model_id = "sface_2021dec"
        embedding_dim = 128

    svc = FacesService(
        embedder=_DummyEmbedder(),
        transient=trans_r,
        main=main_r,
        load_context=lambda _c: None,
        load_gallery=lambda _t: None,
        load_version=lambda _t: 0,
        trace_factory=lambda _c: None,
        gpu_coordinator=coord,
        vram_ledger=ledger,
        worker_id="faces-worker-1",
    )

    # Active pause request makes poll_once ACK immediately and skip GPU crop consumption
    main_r.set(
        GPU_PAUSE_KEY.format(gpu_uuid="gpu-0"),
        json.dumps(
            {
                "request_id": "req-faces-test",
                "gpu_uuid": "gpu-0",
                "requester": "edge-vlm",
                "reason": "triage",
                "requested_at": 300.0,
                "expires_at": 360.0,
            }
        ),
    )
    assert svc.poll_once(block_ms=10) == 0
    raw_ack = main_r.get(
        GPU_PAUSE_ACK_KEY.format(
            gpu_uuid="gpu-0", request_id="req-faces-test", worker_id="faces-worker-1"
        )
    )
    assert raw_ack is not None
    assert json.loads(raw_ack)["worker_id"] == "faces-worker-1"

    # Heartbeat renews faces worker lease and own VRAM lease
    now[0] = 320.0
    svc.heartbeat()
    exp_key = SENTINEL_GPU_RESERVATION_EXP_KEY.format(gpu_uuid="gpu-0")
    assert main_r.zscore(exp_key, f"{SLOT_FACE_ORT_P2}|faces:sface_embed") == pytest.approx(380.0)
    live_workers = coord.list_live_workers(now=320.0)
    assert len(live_workers) == 1
    assert live_workers[0].expires_at == pytest.approx(350.0)


def test_configure_gpu_vram_ledger_faces_role_creates_and_releases_redis_lease():
    from sentinel.faces.service import _release_faces_redis_vram_leases
    from sentinel.inference.gpu import (
        FACES_VRAM_LEASE_TAG,
        GPUInfo,
        configure_gpu_vram_ledger,
    )

    r = fakeredis.FakeRedis()
    gpu = GPUInfo(
        name="NVIDIA GeForce RTX 5060",
        device_index=0,
        compute_capability="12.0",
        total_memory_mb=8192,
        torch_version="2.14.1+cu130",
        cuda_version="13.0",
    )
    try:
        faces_ledger = configure_gpu_vram_ledger(
            gpu, role="faces", apply_hardware_caps=False, redis_client=r
        )
        assert faces_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0
        assert faces_ledger.slot(SLOT_FACE_ORT_P2).allocated_mb == 192

        key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid="gpu-0")
        exp_key = SENTINEL_GPU_RESERVATION_EXP_KEY.format(gpu_uuid="gpu-0")
        owners_key = SENTINEL_GPU_RESERVATION_OWNERS_KEY.format(gpu_uuid="gpu-0")
        field = f"{SLOT_FACE_ORT_P2}|{FACES_VRAM_LEASE_TAG}"
        assert int(r.hget(key, field)) == 192
        assert r.zscore(exp_key, field) is not None
        assert r.hget(owners_key, field).decode() == faces_ledger.owner_id

        _release_faces_redis_vram_leases(faces_ledger, r, gpu_uuid="gpu-0")
        assert r.hget(key, field) is None
        assert r.zscore(exp_key, field) is None
        assert r.hget(owners_key, field) is None
    finally:
        reset_default_vram_ledger(None)


def test_inference_runtime_gpu_pause_pauses_resumes_readers_and_releases_own_leases(monkeypatch):
    import sys
    from types import SimpleNamespace

    from scripts.run_all_pipelines import SharedInferenceRuntime

    r = fakeredis.FakeRedis()
    coord = GPUWorkerCoordinator(r, gpu_uuid="gpu-0")
    coord.register_worker("inference-99", role="inference", pid=99, ttl_s=60.0)

    own_ledger = VRAMLedger(total_memory_mb=8192, device_index=0, owner_id="inf-owner-1")
    other_ledger = VRAMLedger(total_memory_mb=8192, device_index=0, owner_id="faces-owner-2")
    own_ledger.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    other_ledger.coordinate_redis_slot(r, SLOT_FACE_ORT_P2, "faces:sface_embed", 192)

    class _FakeReader:
        def __init__(self) -> None:
            self.paused = False
            self.pause_calls = 0
            self.resume_calls = 0

        def pause(self) -> None:
            self.paused = True
            self.pause_calls += 1

        def resume(self) -> None:
            self.paused = False
            self.resume_calls += 1

    cam_reader = _FakeReader()
    stub = SimpleNamespace(
        gpu=SimpleNamespace(device_index=0),
        gpu_coordinator=coord,
        _worker_id="inference-99",
        _gpu_paused=False,
        _throttle_level=None,
        cameras={1: SimpleNamespace(reader=cam_reader)},
        vram_ledger=own_ledger,
        _status_redis=r,
    )
    stub._pause_readers_for_gpu_pause = SharedInferenceRuntime._pause_readers_for_gpu_pause.__get__(stub)
    stub._resume_readers_from_gpu_pause = SharedInferenceRuntime._resume_readers_from_gpu_pause.__get__(stub)
    stub._drain_gpu_for_pause = SharedInferenceRuntime._drain_gpu_for_pause.__get__(stub)
    stub._poll_gpu_pause = SharedInferenceRuntime._poll_gpu_pause.__get__(stub)
    stub._release_own_redis_vram_leases = SharedInferenceRuntime._release_own_redis_vram_leases.__get__(stub)

    cuda_calls = {"sync": 0, "empty_cache": 0}
    fake_torch = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            synchronize=lambda _idx=None: cuda_calls.__setitem__("sync", cuda_calls["sync"] + 1),
            empty_cache=lambda: cuda_calls.__setitem__("empty_cache", cuda_calls["empty_cache"] + 1),
        )
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    # Trigger active pause request in Redis
    r.set(
        GPU_PAUSE_KEY.format(gpu_uuid="gpu-0"),
        json.dumps(
            {
                "request_id": "req-inf-pause",
                "gpu_uuid": "gpu-0",
                "requester": "edge-vlm",
                "reason": "incident_triage",
                "requested_at": time.time(),
                "expires_at": time.time() + 60.0,
            }
        ),
    )

    assert stub._poll_gpu_pause() is True
    assert cam_reader.paused is True
    assert cam_reader.pause_calls == 1
    assert cuda_calls["sync"] >= 1
    assert cuda_calls["empty_cache"] == 1

    # Release pause -> reader resumes cleanly
    coord.release_pause("req-inf-pause")
    assert stub._poll_gpu_pause() is False
    assert cam_reader.paused is False
    assert cam_reader.resume_calls == 1

    # Clean shutdown releases ONLY own Redis VRAM leases, leaving faces lease untouched
    stub._release_own_redis_vram_leases()
    key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid="gpu-0")
    assert r.hget(key, f"{SLOT_YOLO_PYTORCH}|ultralytics_yolo") is None
    assert int(r.hget(key, f"{SLOT_FACE_ORT_P2}|faces:sface_embed")) == 192


def test_worker_startup_validation_fails_closed_in_production(monkeypatch):
    from types import SimpleNamespace

    from scripts.run_all_pipelines import SharedInferenceRuntime
    from sentinel.config import InferenceConfig, SentinelConfig
    from sentinel.faces.service import _validate_faces_startup

    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SENTINEL_ENV", "production")
    bad_prod = SentinelConfig(
        environment="production",
        inference=InferenceConfig(hardware_acceleration="cpu"),
    )
    assert bad_prod.environment == "production"
    inf_stub = SimpleNamespace(config=bad_prod)
    with pytest.raises(RuntimeError, match="CPU_INFERENCE_FORBIDDEN"):
        SharedInferenceRuntime._validate_startup(inf_stub)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="CPU_INFERENCE_FORBIDDEN"):
        _validate_faces_startup(bad_prod)

    # In test environment, warnings/errors are logged without raising
    monkeypatch.setenv("SENTINEL_ENV", "test")
    bad_test = SentinelConfig(
        environment="test",
        inference=InferenceConfig(hardware_acceleration="cpu"),
    )
    assert bad_test.environment == "test"
    SharedInferenceRuntime._validate_startup(SimpleNamespace(config=bad_test))  # type: ignore[arg-type]
    _validate_faces_startup(bad_test)
