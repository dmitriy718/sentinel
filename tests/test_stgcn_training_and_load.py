"""Task 3 tests: Multi-head GPU Causal ST-GCN training, safe verified loading, and PatternStage wiring."""

from __future__ import annotations

import ast
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from scripts.datasets_patterns import BehavioralCorpusConfig
from scripts.train_stgcn_precursors import _train_stgcn_on_device, train_stgcn_gpu
from sentinel.config import SentinelConfig
from sentinel.gpu_runtime.vram_ledger import (
    SLOT_RISK_FORENSIC_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
)
from sentinel.inference.gpu import GPUInfo, GPUUnavailableError
from sentinel.patterns.manifest import (
    STGCN_MAX_CHECKPOINT_BYTES,
    STGCN_ONNX_FILENAME,
    STGCN_PT_FILENAME,
    STGCNManifestError,
    stgcn_manifest_path_for,
    verify_stgcn_artifact,
    write_stgcn_manifest,
)
from sentinel.patterns.pose import PoseResult
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.patterns.stage import PatternStage
from sentinel.patterns.stgcn import (
    PRECURSOR_CLASSES,
    STGCN_TEMPORAL_WINDOW,
    CausalSTGCNForecaster,
    CausalSTGCNNet,
    PrecursorForecast,
    build_causal_pair_features,
)


def _assert_no_face_imports(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces"), f"{path.name} imports {node.module}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces"), f"{path.name} imports {alias.name}"


def test_no_face_imports_in_stgcn_and_trainer():
    root = Path(__file__).resolve().parent.parent
    _assert_no_face_imports(root / "sentinel" / "patterns" / "stgcn.py")
    _assert_no_face_imports(root / "sentinel" / "patterns" / "manifest.py")
    _assert_no_face_imports(root / "scripts" / "train_stgcn_precursors.py")


def test_train_stgcn_gpu_enforces_cuda_no_cpu_fallback(tmp_path: Path, monkeypatch):
    def _raise_no_gpu(device_index: int = 0):
        raise GPUUnavailableError("no CUDA GPU in unit test")

    monkeypatch.setattr("scripts.train_stgcn_precursors.require_gpu", _raise_no_gpu)
    cfg = BehavioralCorpusConfig(samples_per_class=2, seed=7)
    with pytest.raises(GPUUnavailableError):
        train_stgcn_gpu(cfg, tmp_path / "out", epochs=1)


def test_train_export_verify_and_load_pt_and_onnx(tmp_path: Path):
    cfg = BehavioralCorpusConfig(samples_per_class=3, seed=11)
    summary = _train_stgcn_on_device(
        cfg,
        tmp_path,
        epochs=2,
        device=torch.device("cpu"),
        export_onnx=True,
        opset_version=18,
    )

    pt_path = tmp_path / STGCN_PT_FILENAME
    onnx_path = tmp_path / STGCN_ONNX_FILENAME
    assert pt_path.is_file()
    assert onnx_path.is_file()
    assert pt_path.stat().st_size <= STGCN_MAX_CHECKPOINT_BYTES
    assert onnx_path.stat().st_size <= STGCN_MAX_CHECKPOINT_BYTES
    assert summary["provenance"] == "clean_commercial"
    assert 0.25 <= summary["solo_temperature"] <= 5.0
    assert 0.25 <= summary["pair_temperature"] <= 5.0

    pt_manifest = verify_stgcn_artifact(pt_path)
    onnx_manifest = verify_stgcn_artifact(onnx_path)
    assert pt_manifest.provenance == "clean_commercial"
    assert onnx_manifest.provenance == "clean_commercial"
    assert onnx_manifest.opset_version in (17, 18)

    # Pure Tensor state_dict check via weights_only=True
    loaded_state = torch.load(pt_path, map_location="cpu", weights_only=True)
    assert isinstance(loaded_state, dict)
    assert loaded_state and all(isinstance(v, torch.Tensor) for v in loaded_state.values())

    # Load BOTH verified backends into CausalSTGCNForecaster & check VRAM ledger slots
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    pt_forecaster = CausalSTGCNForecaster(
        checkpoint_path=pt_path,
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=32,
        require_cuda=False,
        require_verified=True,
    )
    onnx_forecaster = CausalSTGCNForecaster(
        checkpoint_path=onnx_path,
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=24,
        require_cuda=False,
        require_verified=True,
    )
    assert pt_forecaster.backend == "pytorch"
    assert onnx_forecaster.backend == "onnx"
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 32
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 24

    rng = np.random.default_rng(19)
    skel = rng.normal(0.0, 0.5, size=(2, STGCN_TEMPORAL_WINDOW, 17, 3)).astype(np.float32)
    skel[:, :, :, 2] = 0.9
    pair = rng.normal(0.0, 0.5, size=(1, STGCN_TEMPORAL_WINDOW, 8)).astype(np.float32)

    out_pt = pt_forecaster.forecast(camera_id=1, keypoints_sequence=skel, pair_features=pair, ts=10.0)
    out_onnx = onnx_forecaster.forecast(camera_id=1, keypoints_sequence=skel, pair_features=pair, ts=10.0)

    assert set(out_pt.scores) == set(PRECURSOR_CLASSES)
    assert set(out_onnx.scores) == set(PRECURSOR_CLASSES)
    for cls_name in PRECURSOR_CLASSES:
        assert abs(out_pt.scores[cls_name] - out_onnx.scores[cls_name]) < 1e-3

    pt_forecaster.close()
    onnx_forecaster.close()
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0


def test_forecaster_refuses_tampered_oversized_and_non_commercial_artifacts(tmp_path: Path):
    net = CausalSTGCNNet()
    pt_path = tmp_path / STGCN_PT_FILENAME
    torch.save({k: v.detach().cpu() for k, v in net.state_dict().items()}, pt_path)
    write_stgcn_manifest(pt_path, format="pt", provenance="clean_commercial")

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)

    # 1. require_verified=True with no checkpoint fails closed
    with pytest.raises(RuntimeError):
        CausalSTGCNForecaster(
            checkpoint_path=None,
            device="cpu",
            vram_ledger=ledger,
            require_cuda=False,
            require_verified=True,
        )
    assert ledger.allocated_mb == 0

    # 2. Tampered SHA-256 fails closed
    tampered_path = tmp_path / "tampered.pt"
    tampered_path.write_bytes(pt_path.read_bytes())
    write_stgcn_manifest(tampered_path, format="pt", provenance="clean_commercial")
    with tampered_path.open("r+b") as handle:
        handle.seek(0)
        b0 = handle.read(1)
        handle.seek(0)
        handle.write(bytes([b0[0] ^ 0xFF]))
    with pytest.raises(RuntimeError):
        CausalSTGCNForecaster(
            checkpoint_path=tampered_path,
            device="cpu",
            vram_ledger=ledger,
            require_cuda=False,
            require_verified=True,
        )
    assert ledger.allocated_mb == 0

    # 3. Non-clean_commercial provenance fails closed
    byod_path = tmp_path / "byod.pt"
    byod_path.write_bytes(pt_path.read_bytes())
    m_path = stgcn_manifest_path_for(byod_path)
    good_manifest = json.loads(stgcn_manifest_path_for(pt_path).read_text(encoding="utf-8"))
    good_manifest["filename"] = byod_path.name
    good_manifest["provenance"] = "research_byod"
    m_path.write_text(json.dumps(good_manifest), encoding="utf-8")
    with pytest.raises(RuntimeError):
        CausalSTGCNForecaster(
            checkpoint_path=byod_path,
            device="cpu",
            vram_ledger=ledger,
            require_cuda=False,
            require_verified=True,
        )
    assert ledger.allocated_mb == 0

    # 4. Oversized (> 16 MB) checkpoint fails closed
    big_path = tmp_path / "oversized.pt"
    with big_path.open("wb") as handle:
        handle.truncate(STGCN_MAX_CHECKPOINT_BYTES + 1)
    with pytest.raises(RuntimeError):
        verify_stgcn_artifact(big_path)
    with pytest.raises(RuntimeError):
        CausalSTGCNForecaster(
            checkpoint_path=big_path,
            device="cpu",
            vram_ledger=ledger,
            require_cuda=False,
            require_verified=True,
        )
    assert ledger.allocated_mb == 0


def test_forecaster_ort_enforces_cuda_provider_when_require_cuda(tmp_path: Path, monkeypatch):
    cfg = BehavioralCorpusConfig(samples_per_class=2, seed=5)
    _train_stgcn_on_device(cfg, tmp_path, epochs=1, device=torch.device("cpu"), export_onnx=True, opset_version=18)
    onnx_path = tmp_path / STGCN_ONNX_FILENAME

    fake_gpu = GPUInfo(
        name="Mock RTX 5060",
        device_index=0,
        compute_capability="12.0",
        total_memory_mb=8192,
        torch_version=torch.__version__,
        cuda_version="13.2",
    )
    monkeypatch.setattr("sentinel.patterns.stgcn.require_gpu", lambda idx=0: fake_gpu)

    class _FakeSession:
        def __init__(self, providers: list[str]) -> None:
            self._providers = providers

        def get_providers(self):
            return list(self._providers)

        def get_inputs(self):
            return [SimpleNamespace(name="skeletons"), SimpleNamespace(name="pair_features")]

        def get_outputs(self):
            return [SimpleNamespace(name="solo_logits"), SimpleNamespace(name="pair_logits")]

        def run(self, outputs, feeds):
            n = feeds["skeletons"].shape[0]
            p = feeds["pair_features"].shape[0]
            return [np.zeros((n, 5), dtype=np.float32), np.zeros((p, 3), dtype=np.float32)]

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    # CPU-only ORT session must be rejected and release VRAM
    with pytest.raises(GPUUnavailableError):
        CausalSTGCNForecaster(
            checkpoint_path=onnx_path,
            vram_ledger=ledger,
            vram_budget_mb=24,
            require_cuda=True,
            require_verified=True,
            session_factory=lambda _p: _FakeSession(["CPUExecutionProvider"]),
        )
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0

    # CUDAExecutionProvider session loads cleanly under SLOT_RISK_FORENSIC_ORT
    forecaster = CausalSTGCNForecaster(
        checkpoint_path=onnx_path,
        vram_ledger=ledger,
        vram_budget_mb=24,
        require_cuda=True,
        require_verified=True,
        session_factory=lambda _p: _FakeSession(["CUDAExecutionProvider"]),
    )
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 24
    forecaster.close()
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0


def _make_standing_kps(cx: float, cy: float = 360.0, scale: float = 90.0) -> tuple[np.ndarray, np.ndarray, tuple[float, float, float, float]]:
    kps = np.zeros((17, 2), dtype=np.float64)
    conf = np.full(17, 0.92, dtype=np.float64)
    kps[0] = [cx, cy - 1.35 * scale]
    kps[5] = [cx - 0.35 * scale, cy - 1.0 * scale]
    kps[6] = [cx + 0.35 * scale, cy - 1.0 * scale]
    kps[7] = [cx - 0.45 * scale, cy - 0.5 * scale]
    kps[8] = [cx + 0.45 * scale, cy - 0.5 * scale]
    kps[9] = [cx - 0.42 * scale, cy - 0.05 * scale]
    kps[10] = [cx + 0.42 * scale, cy - 0.05 * scale]
    kps[11] = [cx - 0.22 * scale, cy]
    kps[12] = [cx + 0.22 * scale, cy]
    kps[13] = [cx - 0.22 * scale, cy + 0.85 * scale]
    kps[14] = [cx + 0.22 * scale, cy + 0.85 * scale]
    kps[15] = [cx - 0.24 * scale, cy + 1.65 * scale]
    kps[16] = [cx + 0.24 * scale, cy + 1.65 * scale]
    box = (cx - 0.6 * scale, cy - 1.5 * scale, cx + 0.6 * scale, cy + 1.75 * scale)
    return kps, conf, box


class _FakePoseWorker:
    def __init__(self) -> None:
        self.running = True
        self.pending: list[PoseResult] = []
        self.stopped = False
        self.counters = SimpleNamespace(dropped={"stale": 0})
        self.gpu_bus = None

    def poll(self, camera_id: int) -> list[PoseResult]:
        out = [r for r in self.pending if r.camera_id == camera_id]
        self.pending = [r for r in self.pending if r.camera_id != camera_id]
        return out

    def submit(self, job) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True
        self.running = False


class _NullTrace:
    def emit(self, *args, **kwargs):
        pass

    def emit_throttled(self, *args, **kwargs):
        pass


def test_pattern_stage_uses_cam_kp_causal_normalizer_pair_features_and_releases_lock(tmp_path: Path):
    worker = _FakePoseWorker()
    entered_forecast = threading.Event()
    allow_finish = threading.Event()
    calls: list[tuple[int, np.ndarray, np.ndarray | None, float | None]] = []

    class _RecordingForecaster:
        def __init__(self) -> None:
            self.closed = False

        def forecast(self, camera_id: int, keypoints_sequence: np.ndarray, *, pair_features=None, ts=None):
            calls.append((camera_id, np.array(keypoints_sequence, copy=True), None if pair_features is None else np.array(pair_features, copy=True), ts))
            entered_forecast.set()
            allow_finish.wait(timeout=2.0)
            return PrecursorForecast(
                camera_id=camera_id,
                scores={k: 0.1 for k in PRECURSOR_CLASSES},
                epistemic_sd=0.02,
                time_to_contact_s=4.5,
                confirmed_precursor=None,
                emit_alert=False,
                device="cuda:0",
            )

        def close(self) -> None:
            self.closed = True

    rec = _RecordingForecaster()
    stage = PatternStage(worker=worker, stgcn_forecaster=rec, spool_dir=tmp_path / "spool")
    settings = EffectivePatternSettings(
        camera_id=1,
        enabled=True,
        sensitivity="standard",
        shadow=False,
        patterns={"rapid_approach": True},
    )
    stage.set_settings(1, settings)

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    tracks = [
        SimpleNamespace(track_id=10, class_name="person", bbox=(360.0, 220.0, 460.0, 520.0), velocity=(5.0, 0.0), created_at=0.0),
        SimpleNamespace(track_id=20, class_name="person", bbox=(640.0, 220.0, 740.0, 520.0), velocity=(-5.0, 0.0), created_at=0.0),
    ]

    # Feed 4 posed frames; on frame 4 mask wrist (joint 10) with conf=0.05 to prove no (0,0) teleportation
    allow_finish.set()
    for step in range(4):
        ts = 100.0 + step * 0.1
        kp1, cf1, b1 = _make_standing_kps(410.0 + step * 6.0)
        kp2, cf2, b2 = _make_standing_kps(690.0 - step * 6.0)
        if step == 3:
            cf1[10] = 0.05  # KeypointHistory masks this to NaN
            kp1[10] = [0.0, 0.0]
        worker.pending.append(
            PoseResult(
                camera_id=1,
                seq=step + 1,
                capture_ts=ts,
                keys=[10, 20],
                boxes=[b1, b2],
                keypoints=np.stack([kp1, kp2], axis=0),
                scores=np.stack([cf1, cf2], axis=0),
                pose_ms=1.2,
            )
        )
        if step < 3:
            stage.process(1, _NullTrace(), frame, tracks, seq=step + 1, capture_ts=ts)

    # On step 3 (4th sample), test that PatternStage._lock is released during stgcn_forecaster.forecast()
    entered_forecast.clear()
    allow_finish.clear()
    proc_done = threading.Event()
    proc_err: list[Exception] = []

    def _run_proc():
        try:
            stage.process(1, _NullTrace(), frame, tracks, seq=4, capture_ts=100.3)
        except Exception as exc:  # pragma: no cover
            proc_err.append(exc)
        finally:
            proc_done.set()

    t = threading.Thread(target=_run_proc, daemon=True)
    t.start()
    assert entered_forecast.wait(timeout=2.0), "ST-GCN forecast was not invoked on cam.kp"

    # Concurrent call to wants_frames() MUST NOT block on PatternStage._lock!
    wants_returned = threading.Event()

    def _probe_lock():
        stage.wants_frames(1)
        wants_returned.set()

    probe = threading.Thread(target=_probe_lock, daemon=True)
    probe.start()
    assert wants_returned.wait(timeout=1.0), "PatternStage._lock stayed held during ST-GCN GPU pass!"
    allow_finish.set()
    t.join(timeout=2.0)
    probe.join(timeout=2.0)
    assert not proc_err

    assert len(calls) == 1
    _cid, skel_in, pair_in, _ts = calls[0]
    assert skel_in.shape == (2, STGCN_TEMPORAL_WINDOW, 17, 3)
    # Causally normalized: hip midpoint is near (0, 0), NOT raw pixels (~410 px)!
    assert np.max(np.abs(skel_in[:, :, :, :2])) < 10.0
    # Masked right wrist on frame -1 held its last valid normalized x (> 0.2), NOT teleported to 0.0!
    assert skel_in[0, -1, 10, 0] > 0.2
    assert skel_in[0, -1, 10, 2] < 0.3
    # Pairwise relational tensor constructed for the 2 tracks
    assert pair_in is not None
    assert pair_in.shape == (1, STGCN_TEMPORAL_WINDOW, 8)
    assert np.all(np.isfinite(pair_in))
    assert stage._cams[1].last_stgcn_forecast is not None
    assert stage.camera_gpu_ms(1) >= 1.2

    # Calling process() again WITHOUT any new PoseResult must NOT invoke stgcn_forecaster again
    stage.process(1, _NullTrace(), frame, tracks, seq=5, capture_ts=100.4)
    assert len(calls) == 1

    # stop() closes stgcn_forecaster cleanly
    stage.stop()
    assert rec.closed is True


def test_pattern_stage_from_config_wires_stgcn_and_cleans_up_on_pose_failure(tmp_path: Path, monkeypatch):
    cfg = SentinelConfig()
    cfg.patterns.enabled = True
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    risk_dir = tmp_path / "models" / "risk"
    risk_dir.mkdir(parents=True, exist_ok=True)

    # Create dummy provisioned ST-GCN checkpoint + manifest
    net = CausalSTGCNNet()
    pt_path = risk_dir / STGCN_PT_FILENAME
    torch.save({k: v.detach().cpu() for k, v in net.state_dict().items()}, pt_path)
    write_stgcn_manifest(pt_path, format="pt", provenance="clean_commercial")

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    closed_flags = {"enet": False, "stgcn": False}

    class _FakeENet:
        def __init__(self, *args, **kwargs) -> None:
            ledger.reserve(SLOT_RISK_FORENSIC_ORT, "risk_enet", 12)

        def close(self) -> None:
            closed_flags["enet"] = True
            ledger.release(SLOT_RISK_FORENSIC_ORT, "risk_enet")

    class _FakeSTGCN:
        def __init__(self, *args, **kwargs) -> None:
            assert kwargs.get("require_verified") is True
            ledger.reserve(SLOT_YOLO_PYTORCH, "stgcn_precursor", 32)

        def close(self) -> None:
            closed_flags["stgcn"] = True
            ledger.release(SLOT_YOLO_PYTORCH, "stgcn_precursor")

    monkeypatch.setattr("sentinel.risk.manifest.enet_model_provisioned", lambda _c: True)
    monkeypatch.setattr("sentinel.risk.eprocess.ENetSession", _FakeENet)
    monkeypatch.setattr("sentinel.patterns.stgcn.CausalSTGCNForecaster", _FakeSTGCN)
    # Pose model is intentionally NOT provisioned in tmp_path so PoseEngine init fails!
    stage = PatternStage.from_config(cfg, vram_ledger=ledger, start_worker=False)

    assert not stage.available
    assert closed_flags["enet"] is True
    assert closed_flags["stgcn"] is True
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0
    assert stage.stgcn_forecaster is None
    assert stage._enet_session is None


def test_build_causal_pair_features_zero_future_leakage():
    rng = np.random.default_rng(31)
    raw_a = np.zeros((24, 17, 3), dtype=np.float64)
    raw_b = np.zeros((24, 17, 3), dtype=np.float64)
    ts = np.arange(24, dtype=np.float64) * 0.1
    for t in range(24):
        kp1, cf1, _ = _make_standing_kps(300.0 + t * 4.0)
        kp2, cf2, _ = _make_standing_kps(520.0 - t * 3.0)
        raw_a[t, :, :2] = kp1
        raw_a[t, :, 2] = cf1
        raw_b[t, :, :2] = kp2
        raw_b[t, :, 2] = cf2

    raw_a_mut = raw_a.copy()
    raw_b_mut = raw_b.copy()
    raw_a_mut[12:, :, :2] += rng.normal(0.0, 250.0, size=(12, 17, 2))
    raw_b_mut[12:, :, :2] += rng.normal(0.0, 250.0, size=(12, 17, 2))

    pf_a = build_causal_pair_features(raw_a, raw_b, ts, group_size=2.0)
    pf_b = build_causal_pair_features(raw_a_mut, raw_b_mut, ts, group_size=2.0)
    assert pf_a.shape == (24, 8)
    assert np.all(np.isfinite(pf_a))
    assert np.array_equal(pf_a[:12], pf_b[:12])


def test_forecaster_refuses_non_tensor_pt_payload_and_trainer_blocks_byod(tmp_path: Path):
    # 1. Non-pure-Tensor state_dict refused even when SHA-256 manifest matches
    bad_pt = tmp_path / "non_tensor.pt"
    torch.save({"weight": torch.zeros(2, 2), "bad_meta": "not-a-tensor"}, bad_pt)
    write_stgcn_manifest(bad_pt, format="pt", provenance="clean_commercial")
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    with pytest.raises(STGCNManifestError):
        CausalSTGCNForecaster(
            checkpoint_path=bad_pt,
            device="cpu",
            vram_ledger=ledger,
            require_cuda=False,
            require_verified=True,
        )
    assert ledger.allocated_mb == 0

    # 2. Trainer refuses corpus directory tagged research_byod
    byod_dir = tmp_path / "byod_corpus"
    byod_dir.mkdir(parents=True)
    np.savez_compressed(
        byod_dir / "corpus.npz",
        primary_skeletons=np.zeros((4, 24, 17, 3), dtype=np.float32),
        pair_features=np.zeros((4, 24, 8), dtype=np.float32),
        solo_labels=np.zeros((4, 5), dtype=np.float32),
        pair_labels=np.zeros((4, 3), dtype=np.float32),
        is_hard_negative=np.zeros((4,), dtype=bool),
    )
    (byod_dir / "metadata.json").write_text(json.dumps({"provenance": "research_byod"}), encoding="utf-8")
    with pytest.raises(STGCNManifestError):
        _train_stgcn_on_device(byod_dir, tmp_path / "out_byod", epochs=1, device=torch.device("cpu"))


def test_pattern_stage_from_config_prefers_onnx_and_stop_releases_vram(tmp_path: Path, monkeypatch):
    cfg = SentinelConfig()
    cfg.patterns.enabled = True
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    risk_dir = tmp_path / "models" / "risk"
    risk_dir.mkdir(parents=True, exist_ok=True)

    # Export BOTH .pt and .onnx into risk_dir; from_config must prefer .onnx!
    _train_stgcn_on_device(
        BehavioralCorpusConfig(samples_per_class=2, seed=13),
        risk_dir,
        epochs=1,
        device=torch.device("cpu"),
        export_onnx=True,
        opset_version=18,
    )

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    seen_ckpt: list[Path] = []

    class _FakeLoadedSTGCN:
        def __init__(self, *, checkpoint_path=None, vram_ledger=None, require_verified=False, **kwargs) -> None:
            assert require_verified is True
            seen_ckpt.append(Path(checkpoint_path))
            self._ledger = vram_ledger
            if vram_ledger is not None:
                vram_ledger.reserve(SLOT_RISK_FORENSIC_ORT, "stgcn_precursor", 24)

        def close(self) -> None:
            if self._ledger is not None:
                self._ledger.release(SLOT_RISK_FORENSIC_ORT, "stgcn_precursor")

    class _FakePoseEngine:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr("sentinel.risk.manifest.enet_model_provisioned", lambda _c: False)
    monkeypatch.setattr("sentinel.patterns.stgcn.CausalSTGCNForecaster", _FakeLoadedSTGCN)
    monkeypatch.setattr("sentinel.patterns.manifest.resolve_pose_model", lambda _d: tmp_path / "pose.onnx")
    monkeypatch.setattr("sentinel.patterns.pose.PoseEngine", _FakePoseEngine)

    stage = PatternStage.from_config(cfg, vram_ledger=ledger, start_worker=False)
    assert seen_ckpt == [risk_dir / STGCN_ONNX_FILENAME]
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 24
    stage.stop()
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocated_mb == 0


def test_forecaster_concurrent_forecast_and_close_thread_safety():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    forecaster = CausalSTGCNForecaster(
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=32,
        require_cuda=False,
        allow_untrained=True,
    )
    rng = np.random.default_rng(77)
    skel = rng.normal(0.0, 0.4, size=(2, STGCN_TEMPORAL_WINDOW, 17, 3)).astype(np.float32)
    skel[:, :, :, 2] = 0.9
    pair = rng.normal(0.0, 0.4, size=(1, STGCN_TEMPORAL_WINDOW, 8)).astype(np.float32)

    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def _worker(cam_id: int) -> None:
        try:
            barrier.wait(timeout=3.0)
            for step in range(8):
                out = forecaster.forecast(camera_id=cam_id, keypoints_sequence=skel, pair_features=pair, ts=float(step))
                assert set(out.scores) == set(PRECURSOR_CLASSES)
                if step == 3 and cam_id == 1:
                    # Verify net stays cleanly in eval mode between serialized forecast calls
                    with forecaster._infer_lock:
                        if forecaster.net is not None:
                            assert forecaster.net.training is False
                if step == 5 and cam_id == 2:
                    forecaster.close()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(cid,), daemon=True) for cid in range(1, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0

    # Calling forecast() after close() returns calm empty output cleanly (never raises)
    after = forecaster.forecast(camera_id=9, keypoints_sequence=skel, pair_features=pair, ts=99.0)
    assert set(after.scores) == set(PRECURSOR_CLASSES)
    assert all(v == 0.0 for v in after.scores.values())
    assert after.emit_alert is False


def test_trainer_rejects_mapping_without_provenance_and_accepts_clean_commercial(tmp_path: Path):
    base_mapping = {
        "primary_skeletons": np.zeros((4, STGCN_TEMPORAL_WINDOW, 17, 3), dtype=np.float32),
        "pair_features": np.zeros((4, STGCN_TEMPORAL_WINDOW, 8), dtype=np.float32),
        "solo_labels": np.zeros((4, 5), dtype=np.float32),
        "pair_labels": np.zeros((4, 3), dtype=np.float32),
        "is_hard_negative": np.zeros((4,), dtype=bool),
    }
    # Missing provenance must fail closed!
    with pytest.raises(STGCNManifestError):
        _train_stgcn_on_device(base_mapping, tmp_path / "missing_prov", epochs=1, device=torch.device("cpu"))

    # Explicit non-commercial provenance must fail closed!
    byod_mapping = dict(base_mapping, provenance="research_byod")
    with pytest.raises(STGCNManifestError):
        _train_stgcn_on_device(byod_mapping, tmp_path / "byod_prov", epochs=1, device=torch.device("cpu"))

    # Explicit clean_commercial provenance succeeds cleanly
    clean_mapping = dict(base_mapping, provenance="clean_commercial")
    summary = _train_stgcn_on_device(
        clean_mapping,
        tmp_path / "clean_prov",
        epochs=1,
        device=torch.device("cpu"),
        export_onnx=False,
    )
    assert summary["provenance"] == "clean_commercial"


def test_verify_sidecar_filename_mismatch_and_stage_crowd_actor_norm_and_error_ms_reset(tmp_path: Path):
    # 1. Sidecar manifest filename mismatch fails closed
    net = CausalSTGCNNet()
    orig_pt = tmp_path / STGCN_PT_FILENAME
    torch.save({k: v.detach().cpu() for k, v in net.state_dict().items()}, orig_pt)
    write_stgcn_manifest(orig_pt, format="pt", provenance="clean_commercial")

    renamed_pt = tmp_path / "renamed_other.pt"
    renamed_pt.write_bytes(orig_pt.read_bytes())
    stgcn_manifest_path_for(renamed_pt).write_text(
        stgcn_manifest_path_for(orig_pt).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(STGCNManifestError, match="filename mismatch"):
        verify_stgcn_artifact(renamed_pt)

    # 2. Crowd actor_norm uses max(len(by_key), len(cam.kp)), and error path resets last_stgcn_ms to 0.0
    worker = _FakePoseWorker()
    seen_pairs: list[np.ndarray | None] = []
    should_fail = {"flag": False}

    class _CrowdProbeForecaster:
        def forecast(self, camera_id: int, keypoints_sequence: np.ndarray, *, pair_features=None, ts=None):
            seen_pairs.append(None if pair_features is None else np.array(pair_features, copy=True))
            if should_fail["flag"]:
                raise RuntimeError("transient CUDA fault")
            return PrecursorForecast(
                camera_id=camera_id,
                scores={k: 0.1 for k in PRECURSOR_CLASSES},
                epistemic_sd=0.01,
                time_to_contact_s=5.0,
                confirmed_precursor=None,
                emit_alert=False,
                device="cuda:0",
            )

    stage = PatternStage(worker=worker, stgcn_forecaster=_CrowdProbeForecaster(), spool_dir=tmp_path / "spool")
    stage.set_settings(
        1,
        EffectivePatternSettings(
            camera_id=1,
            enabled=True,
            sensitivity="standard",
            shadow=False,
            patterns={"rapid_approach": True},
        ),
    )

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    # 6 tracked people in scene, but only 2 receive poses (simulating MAX_CROPS_PER_FRAME cap)
    tracks = [
        SimpleNamespace(
            track_id=10 + i,
            class_name="person",
            bbox=(100.0 + i * 90.0, 220.0, 180.0 + i * 90.0, 520.0),
            velocity=(2.0, 0.0),
            created_at=0.0,
        )
        for i in range(6)
    ]

    for step in range(4):
        ts = 200.0 + step * 0.1
        kp1, cf1, b1 = _make_standing_kps(140.0 + step * 4.0)
        kp2, cf2, b2 = _make_standing_kps(230.0 - step * 4.0)
        worker.pending.append(
            PoseResult(
                camera_id=1,
                seq=step + 1,
                capture_ts=ts,
                keys=[10, 11],
                boxes=[b1, b2],
                keypoints=np.stack([kp1, kp2], axis=0),
                scores=np.stack([cf1, cf2], axis=0),
                pose_ms=1.0,
            )
        )
        stage.process(1, _NullTrace(), frame, tracks, seq=step + 1, capture_ts=ts)

    assert len(seen_pairs) == 1
    assert seen_pairs[0] is not None
    # actor_norm column (index 7) reflects all 6 tracked people (6 / 12 = 0.5), NOT just 2 posed!
    assert seen_pairs[0][0, -1, 7] == pytest.approx(6.0 / 12.0, abs=1e-5)

    # Seed non-zero last_stgcn_ms then trigger a forecast exception -> must reset last_stgcn_ms to 0.0!
    stage._cams[1].last_stgcn_ms = 4.25
    should_fail["flag"] = True
    kp1, cf1, b1 = _make_standing_kps(160.0)
    kp2, cf2, b2 = _make_standing_kps(210.0)
    worker.pending.append(
        PoseResult(
            camera_id=1,
            seq=5,
            capture_ts=200.4,
            keys=[10, 11],
            boxes=[b1, b2],
            keypoints=np.stack([kp1, kp2], axis=0),
            scores=np.stack([cf1, cf2], axis=0),
            pose_ms=1.0,
        )
    )
    stage.process(1, _NullTrace(), frame, tracks, seq=5, capture_ts=200.4)
    assert stage._cams[1].last_stgcn_ms == 0.0
