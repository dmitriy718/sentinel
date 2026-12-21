"""Rank 29 tests: Ed25519 ST-GCN manifest signing, allow_untrained=False, shadow mode & truthful status."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from scripts.datasets_patterns import BehavioralCorpusConfig
from scripts.train_stgcn_precursors import _train_stgcn_on_device
from sentinel.config import SentinelConfig
from sentinel.gpu_runtime.vram_ledger import VRAMLedger
from sentinel.patterns.manifest import (
    PRECURSOR_CLASSES,
    STGCN_ONNX_FILENAME,
    STGCN_PT_FILENAME,
    STGCNArtifactError,
    STGCNManifest,
    STGCNManifestError,
    ed25519_public_key_fingerprint,
    sha256_file,
    sign_stgcn_manifest,
    stgcn_manifest_path_for,
    stgcn_manifest_signing_payload,
    verify_stgcn_artifact,
    verify_stgcn_manifest_signature,
    write_stgcn_manifest,
)
from sentinel.patterns.pose import PoseResult
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.patterns.stage import PatternStage
from sentinel.patterns.stgcn import (
    CausalSTGCNForecaster,
    PrecursorForecast,
)


def _generate_ed25519_pem_pair() -> tuple[bytes, bytes]:
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.PKCS8,
        encryption_algorithm=NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def _make_standing_kps(
    cx: float, cy: float = 360.0, scale: float = 90.0
) -> tuple[np.ndarray, np.ndarray, tuple[float, float, float, float]]:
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
        self.counters = SimpleNamespace(
            dropped={"stale": 0, "queue": 0, "error": 0},
            pose_ms=[],
            posed_at=[],
            crops_posed=0,
        )
        self.breaker = SimpleNamespace(
            snapshot=lambda: {"state": "closed", "backoff_s": 30.0, "retry_in_s": None, "opened": 0},
            last_error=None,
        )
        self.engine = SimpleNamespace(provider="CUDAExecutionProvider")
        self.gpu_bus = None

    def poll(self, camera_id: int) -> list[PoseResult]:
        out = [r for r in self.pending if r.camera_id == camera_id]
        self.pending = [r for r in self.pending if r.camera_id != camera_id]
        return out

    def submit(self, job) -> None:
        pass

    def stop(self) -> None:
        self.running = False


class _RecordingTrace:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def emit(self, category: str, msg: str, **kwargs) -> None:
        self.events.append((category, msg, dict(kwargs)))

    def emit_throttled(self, _key: str, _interval: float, category: str, msg: str, **kwargs) -> None:
        self.events.append((category, msg, dict(kwargs)))


def test_ed25519_manifest_signing_and_tamper_rejection(tmp_path: Path):
    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    _other_priv, other_pub_pem = _generate_ed25519_pem_pair()
    expected_fp = ed25519_public_key_fingerprint(pub_pem)

    cfg = BehavioralCorpusConfig(samples_per_class=3, seed=29)
    summary = _train_stgcn_on_device(
        cfg,
        tmp_path,
        epochs=2,
        device=torch.device("cpu"),
        export_onnx=True,
        opset_version=18,
        dataset_version="consented-site-a-v2.1",
        dataset_kind="consented_field",
        signing_private_key_pem=priv_pem,
    )

    assert summary["signed"] is True
    assert summary["dataset_version"] == "consented-site-a-v2.1"
    assert summary["dataset_kind"] == "consented_field"
    ev = summary["eval_metrics"]
    for key in ("val_pr_auc", "val_ece", "shadow_fpr", "lead_time_s", "val_samples"):
        assert key in ev
    assert 0.0 <= ev["val_pr_auc"] <= 1.0
    assert 0.0 <= ev["val_ece"] <= 1.0
    assert 0.0 <= ev["shadow_fpr"] <= 1.0
    assert ev["lead_time_s"] >= 0.0
    assert ev["val_samples"] >= 1

    pt_path = tmp_path / STGCN_PT_FILENAME
    onnx_path = tmp_path / STGCN_ONNX_FILENAME

    # 1. Valid signed artifacts verify cleanly against the pinned Ed25519 public key
    pt_m = verify_stgcn_artifact(pt_path, signing_public_key_pem=pub_pem, require_signature=True)
    onnx_m = verify_stgcn_artifact(onnx_path, signing_public_key_pem=pub_pem, require_signature=True)
    assert pt_m.signature_b64 is not None
    assert pt_m.signer_fingerprint == expected_fp
    assert onnx_m.signer_fingerprint == expected_fp
    assert pt_m.dataset_version == "consented-site-a-v2.1"
    assert pt_m.dataset_kind == "consented_field"
    assert verify_stgcn_manifest_signature(pt_m.to_dict(), pub_pem) is True

    # Canonical signing payload excludes signature_b64 & signer_fingerprint
    preimage = stgcn_manifest_signing_payload(pt_m.to_dict())
    assert b"signature_b64" not in preimage
    assert b"signer_fingerprint" not in preimage

    # Loading into CausalSTGCNForecaster marks signature_verified=True
    fc = CausalSTGCNForecaster(
        checkpoint_path=onnx_path,
        device="cpu",
        require_cuda=False,
        require_verified=True,
        signing_public_key_pem=pub_pem,
        require_signature=True,
    )
    assert fc.signature_verified is True
    fc.close()

    # 2. Wrong public key fails closed
    with pytest.raises(STGCNArtifactError):
        verify_stgcn_artifact(pt_path, signing_public_key_pem=other_pub_pem, require_signature=True)

    # 3. require_signature=True without a public key fails closed
    with pytest.raises(STGCNArtifactError):
        verify_stgcn_artifact(pt_path, signing_public_key_pem=None, require_signature=True)

    # 4. Modifying 1 byte of the .pt artifact fails closed
    tampered_pt = tmp_path / "tampered_byte.pt"
    tampered_pt.write_bytes(pt_path.read_bytes())
    raw_m = json.loads(stgcn_manifest_path_for(pt_path).read_text(encoding="utf-8"))
    raw_m["filename"] = tampered_pt.name
    signed_m = sign_stgcn_manifest(raw_m, priv_pem)
    stgcn_manifest_path_for(tampered_pt).write_text(json.dumps(signed_m), encoding="utf-8")
    # Valid before 1-byte flip
    verify_stgcn_artifact(tampered_pt, signing_public_key_pem=pub_pem, require_signature=True)
    # Flip 1 byte in artifact
    with tampered_pt.open("r+b") as handle:
        handle.seek(0)
        b0 = handle.read(1)
        handle.seek(0)
        handle.write(bytes([b0[0] ^ 0x01]))
    with pytest.raises(STGCNArtifactError):
        verify_stgcn_artifact(tampered_pt, signing_public_key_pem=pub_pem, require_signature=True)

    # 5. Simultaneous artifact + sibling manifest sha256 tampering STILL fails closed!
    forged_m = dict(signed_m)
    forged_m["sha256"] = sha256_file(tampered_pt)
    forged_m["size_bytes"] = tampered_pt.stat().st_size
    stgcn_manifest_path_for(tampered_pt).write_text(json.dumps(forged_m), encoding="utf-8")
    with pytest.raises(STGCNArtifactError, match="signature"):
        verify_stgcn_artifact(tampered_pt, signing_public_key_pem=pub_pem, require_signature=True)

    # 6. Editing eval_metrics in .manifest.json fails closed!
    edited_eval_path = tmp_path / "edited_eval.onnx"
    edited_eval_path.write_bytes(onnx_path.read_bytes())
    onnx_raw = json.loads(stgcn_manifest_path_for(onnx_path).read_text(encoding="utf-8"))
    onnx_raw["filename"] = edited_eval_path.name
    onnx_signed = sign_stgcn_manifest(onnx_raw, priv_pem)
    onnx_signed["eval_metrics"] = dict(onnx_signed["eval_metrics"], val_pr_auc=0.9999)
    stgcn_manifest_path_for(edited_eval_path).write_text(json.dumps(onnx_signed), encoding="utf-8")
    with pytest.raises(STGCNArtifactError, match="signature"):
        verify_stgcn_artifact(edited_eval_path, signing_public_key_pem=pub_pem, require_signature=True)

    # 7. Unsigned manifest fails closed when signing_public_key_pem is provided
    unsigned_pt = tmp_path / "unsigned.pt"
    unsigned_pt.write_bytes(pt_path.read_bytes())
    write_stgcn_manifest(unsigned_pt, format="pt", provenance="clean_commercial")
    with pytest.raises(STGCNArtifactError, match="missing Ed25519 signature"):
        verify_stgcn_artifact(unsigned_pt, signing_public_key_pem=pub_pem)

    # 8. Backward compatibility: legacy manifest dict without Rank-29 fields parses cleanly
    legacy = {
        k: v
        for k, v in pt_m.to_dict().items()
        if k not in {"dataset_version", "dataset_kind", "eval_metrics", "signature_b64", "signer_fingerprint"}
    }
    parsed_legacy = STGCNManifest.from_dict(legacy)
    assert parsed_legacy.dataset_version == ""
    assert parsed_legacy.dataset_kind == "synthetic_clean_room"
    assert parsed_legacy.eval_metrics == {}
    assert parsed_legacy.signature_b64 is None


def test_forecaster_rejects_untrained_by_default_and_allows_explicit_opt_in():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)

    # Default allow_untrained=False MUST reject instantiation without checkpoint_path
    with pytest.raises((STGCNManifestError, ValueError, RuntimeError)):
        CausalSTGCNForecaster(device="cpu", vram_ledger=ledger, vram_budget_mb=32, require_cuda=False)
    assert ledger.allocated_mb == 0

    # Explicit allow_untrained=True still works for architecture-only tests
    forecaster = CausalSTGCNForecaster(
        device="cpu",
        vram_ledger=ledger,
        vram_budget_mb=32,
        require_cuda=False,
        allow_untrained=True,
    )
    assert forecaster.manifest is None
    assert forecaster.signature_verified is False
    assert ledger.allocated_mb == 32
    forecaster.close()
    assert ledger.allocated_mb == 0


def test_pattern_stage_status_unprovisioned_active_shadow_and_sig_failure(tmp_path: Path, monkeypatch):
    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    _other_priv, other_pub_pem = _generate_ed25519_pem_pair()

    # (a) Unprovisioned state
    stage_unprov = PatternStage(worker=_FakePoseWorker(), spool_dir=tmp_path / "spool_unprov")
    st_unprov = stage_unprov.status()["stgcn"]
    assert st_unprov["active"] is False
    assert st_unprov["shadow_mode"] is False
    assert st_unprov["backend"] is None
    assert st_unprov["model_name"] is None
    assert st_unprov["sha256"] is None
    assert st_unprov["provenance"] is None
    assert st_unprov["dataset_version"] is None
    assert st_unprov["dataset_kind"] is None
    assert st_unprov["signature_verified"] is False
    assert st_unprov["eval_metrics"] == {}
    assert st_unprov["solo_temperature"] is None
    assert st_unprov["pair_temperature"] is None
    assert st_unprov["inactive_reason"] == "not_provisioned"

    # (b) Provisioned & signed active ONNX forecaster
    model_dir = tmp_path / "models" / "risk"
    model_dir.mkdir(parents=True)
    _train_stgcn_on_device(
        BehavioralCorpusConfig(samples_per_class=3, seed=41),
        model_dir,
        epochs=1,
        device=torch.device("cpu"),
        export_onnx=True,
        opset_version=18,
        dataset_version="hybrid-v2026.12",
        dataset_kind="hybrid_clean_room",
        signing_private_key_pem=priv_pem,
    )
    onnx_path = model_dir / STGCN_ONNX_FILENAME
    fc_active = CausalSTGCNForecaster(
        checkpoint_path=onnx_path,
        device="cpu",
        require_cuda=False,
        require_verified=True,
        signing_public_key_pem=pub_pem,
        require_signature=True,
    )
    stage_active = PatternStage(
        worker=_FakePoseWorker(),
        stgcn_forecaster=fc_active,
        stgcn_shadow_mode=False,
        spool_dir=tmp_path / "spool_active",
    )
    st_active = stage_active.status()["stgcn"]
    assert st_active["active"] is True
    assert st_active["shadow_mode"] is False
    assert st_active["backend"] == "onnxruntime_cpu"
    assert st_active["model_name"] == "sentinel-stgcn-precursor-v1"
    assert st_active["sha256"] == sha256_file(onnx_path)
    assert st_active["provenance"] == "clean_commercial"
    assert st_active["dataset_version"] == "hybrid-v2026.12"
    assert st_active["dataset_kind"] == "hybrid_clean_room"
    assert st_active["signature_verified"] is True
    assert st_active["signer_fingerprint"] == ed25519_public_key_fingerprint(pub_pem)
    assert "val_pr_auc" in st_active["eval_metrics"]
    assert "val_ece" in st_active["eval_metrics"]
    assert "shadow_fpr" in st_active["eval_metrics"]
    assert 0.25 <= st_active["solo_temperature"] <= 5.0
    assert 0.25 <= st_active["pair_temperature"] <= 5.0
    assert st_active["inactive_reason"] is None

    # (c) Provisioned & signed shadow mode
    stage_shadow = PatternStage(
        worker=_FakePoseWorker(),
        stgcn_forecaster=fc_active,
        stgcn_shadow_mode=True,
        spool_dir=tmp_path / "spool_shadow",
    )
    st_shadow = stage_shadow.status()["stgcn"]
    assert st_shadow["active"] is True
    assert st_shadow["shadow_mode"] is True
    assert st_shadow["signature_verified"] is True
    assert st_shadow["inactive_reason"] is None

    fc_active.close()
    assert stage_active.status()["stgcn"]["active"] is False

    # (d) PatternStage.from_config with mismatched signing public key fails closed on ST-GCN
    wrong_pub_path = tmp_path / "wrong_pub.pem"
    wrong_pub_path.write_bytes(other_pub_pem)

    cfg = SentinelConfig()
    cfg.patterns.enabled = True
    cfg.patterns.stgcn_signing_public_key_path = str(wrong_pub_path)
    cfg.patterns.stgcn_require_signature = True
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.storage.logs_dir = str(tmp_path / "logs")

    class _FakePoseEngine:
        provider = "CUDAExecutionProvider"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr("sentinel.risk.manifest.enet_model_provisioned", lambda _c: False)
    monkeypatch.setattr("sentinel.patterns.manifest.resolve_pose_model", lambda _d: tmp_path / "pose.onnx")
    monkeypatch.setattr("sentinel.patterns.pose.PoseEngine", _FakePoseEngine)

    stage_bad_sig = PatternStage.from_config(cfg, start_worker=False)
    st_bad = stage_bad_sig.status()["stgcn"]
    assert stage_bad_sig.stgcn_forecaster is None
    assert st_bad["active"] is False
    assert st_bad["signature_verified"] is False
    assert st_bad["inactive_reason"] == "signature_verification_failed"
    stage_bad_sig.stop()


def test_stgcn_shadow_mode_records_telemetry_without_tilting_live_eprocess(tmp_path: Path):
    """When stgcn_shadow_mode=True, ST-GCN runs & logs telemetry without altering live alert E-process."""

    class _HighPrecursorForecaster:
        backend = "onnx"
        device = "cuda:0"
        manifest = None
        signature_verified = True
        _closed = False

        def __init__(self) -> None:
            self.calls = 0

        def forecast(self, camera_id: int, keypoints_sequence: np.ndarray, *, pair_features=None, ts=None):
            self.calls += 1
            return PrecursorForecast(
                camera_id=camera_id,
                scores={k: (0.95 if k == "approach_surge" else 0.05) for k in PRECURSOR_CLASSES},
                epistemic_sd=0.01,
                time_to_contact_s=0.45,
                confirmed_precursor="approach_surge",
                emit_alert=True,
                device="cuda:0",
            )

        def close(self) -> None:
            self._closed = True

    def _run_scenario(*, stgcn_forecaster, shadow_mode: bool, tag: str):
        worker = _FakePoseWorker()
        trace = _RecordingTrace()
        stage = PatternStage(
            worker=worker,
            stgcn_forecaster=stgcn_forecaster,
            stgcn_shadow_mode=shadow_mode,
            spool_dir=tmp_path / f"spool_{tag}",
        )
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
        observed_stgcn_args: list[object] = []

        # Run 8 frames of two people approaching quickly so interaction gate opens and ST-GCN runs
        last_out = None
        for step in range(8):
            ts = 1000.0 + step * 0.1
            x1 = 360.0 + step * 18.0
            x2 = 640.0 - step * 18.0
            tracks = [
                SimpleNamespace(
                    track_id=10,
                    class_name="person",
                    bbox=(x1 - 50.0, 220.0, x1 + 50.0, 520.0),
                    velocity=(180.0, 0.0),
                    created_at=990.0,
                ),
                SimpleNamespace(
                    track_id=20,
                    class_name="person",
                    bbox=(x2 - 50.0, 220.0, x2 + 50.0, 520.0),
                    velocity=(-180.0, 0.0),
                    created_at=990.0,
                ),
            ]
            kp1, cf1, b1 = _make_standing_kps(x1)
            kp2, cf2, b2 = _make_standing_kps(x2)
            worker.pending.append(
                PoseResult(
                    camera_id=1,
                    seq=step + 1,
                    capture_ts=ts,
                    keys=[10, 20],
                    boxes=[b1, b2],
                    keypoints=np.stack([kp1, kp2], axis=0),
                    scores=np.stack([cf1, cf2], axis=0),
                    pose_ms=1.0,
                )
            )
            if step == 1 and 1 in stage._cams:
                # Wrap cam.events.observe to record exact stgcn_forecast argument delivered to live E-process
                orig_observe = stage._cams[1].events.observe

                def _wrapped_observe(*args, _orig=orig_observe, **kwargs):
                    observed_stgcn_args.append(kwargs.get("stgcn_forecast"))
                    return _orig(*args, **kwargs)

                stage._cams[1].events.observe = _wrapped_observe
            last_out = stage.process(1, trace, frame, tracks, seq=step + 1, capture_ts=ts)
        return stage, trace, last_out, observed_stgcn_args

    fc_live = _HighPrecursorForecaster()
    fc_shadow = _HighPrecursorForecaster()

    stage_live, _trace_live, out_live, live_args = _run_scenario(
        stgcn_forecaster=fc_live, shadow_mode=False, tag="live"
    )
    stage_shadow, trace_shadow, out_shadow, shadow_args = _run_scenario(
        stgcn_forecaster=fc_shadow, shadow_mode=True, tag="shadow"
    )
    stage_none, _trace_none, _out_none, none_args = _run_scenario(
        stgcn_forecaster=None, shadow_mode=False, tag="none"
    )

    # 1. Shadow mode STILL evaluates ST-GCN and records forecast + shadow telemetry + trace
    assert fc_shadow.calls >= 1
    assert stage_shadow._cams[1].last_stgcn_forecast is not None
    shadow_status = stage_shadow.status()["stgcn"]
    assert shadow_status["shadow_mode"] is True
    assert shadow_status["shadow_forecasts_total"] == fc_shadow.calls
    assert shadow_status["shadow_confirmed_total"] == fc_shadow.calls
    assert any(kw.get("stgcn_shadow") is True for _s, _m, kw in trace_shadow.events)

    # 2. Shadow mode NEVER injects "sg" into live perception packet, while live mode DOES
    assert out_live is not None and out_live.pt is not None and "sg" in out_live.pt
    assert out_shadow is not None and (out_shadow.pt is None or "sg" not in out_shadow.pt)

    # 3. Shadow mode NEVER passes stgcn_forecast into SequentialRiskGate.observe (zero E-process tilting!)
    assert len(shadow_args) > 0
    assert all(arg is None for arg in shadow_args)
    assert all(arg is None for arg in none_args)
    assert any(arg is not None for arg in live_args)
    assert stage_shadow._cams[1].last_max_log_e == pytest.approx(
        stage_none._cams[1].last_max_log_e, abs=1e-12
    )
    assert stage_shadow._cams[1].last_e_ratio == pytest.approx(
        stage_none._cams[1].last_e_ratio, abs=1e-12
    )


def test_trainer_cli_signing_key_and_api_stgcn_status_block(tmp_path: Path, monkeypatch):
    import time

    from scripts import train_stgcn_precursors as trainer_mod
    from sentinel.api.patterns import _stgcn_block

    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    key_file = tmp_path / "stgcn_sign.pem"
    key_file.write_bytes(priv_pem)
    captured: dict[str, object] = {}

    def _fake_train_gpu(source, out_dir, **kwargs):
        captured["source"] = source
        captured["out_dir"] = out_dir
        captured.update(kwargs)
        return _train_stgcn_on_device(
            BehavioralCorpusConfig(samples_per_class=2, seed=55),
            out_dir,
            epochs=1,
            device=torch.device("cpu"),
            export_onnx=False,
            dataset_version=kwargs.get("dataset_version"),
            dataset_kind=kwargs.get("dataset_kind"),
            signing_private_key_pem=kwargs.get("signing_private_key_pem"),
        )

    monkeypatch.setattr(trainer_mod, "train_stgcn_gpu", _fake_train_gpu)
    out_dir = tmp_path / "cli_out"
    rc = trainer_mod.main(
        [
            "--out-dir",
            str(out_dir),
            "--epochs",
            "1",
            "--no-onnx",
            "--dataset-version",
            "cli-consented-v3",
            "--dataset-kind",
            "consented_field",
            "--signing-key",
            str(key_file),
        ]
    )
    assert rc == 0
    assert captured["signing_private_key_pem"] == priv_pem
    verified = verify_stgcn_artifact(
        out_dir / STGCN_PT_FILENAME,
        signing_public_key_pem=pub_pem,
        require_signature=True,
    )
    assert verified.dataset_version == "cli-consented-v3"
    assert verified.dataset_kind == "consented_field"
    assert "val_pr_auc" in verified.eval_metrics

    # API /api/patterns/status _stgcn_block pass-through & stale fallback
    cfg = SentinelConfig()
    stale = _stgcn_block(None, cfg)
    assert stale["active"] is False
    assert stale["inactive_reason"] == "not_provisioned"
    fresh = _stgcn_block(
        {
            "updated_at": time.time(),
            "stgcn": {
                "active": True,
                "shadow_mode": True,
                "backend": "onnxruntime_cuda",
                "model_name": verified.name,
                "sha256": verified.sha256,
                "provenance": verified.provenance,
                "dataset_version": verified.dataset_version,
                "dataset_kind": verified.dataset_kind,
                "signature_verified": True,
                "eval_metrics": verified.eval_metrics,
                "solo_temperature": verified.solo_temperature,
                "pair_temperature": verified.pair_temperature,
                "inactive_reason": None,
            },
        },
        cfg,
    )
    assert fresh["active"] is True
    assert fresh["shadow_mode"] is True
    assert fresh["signature_verified"] is True
    assert fresh["dataset_version"] == "cli-consented-v3"


def test_no_face_imports_in_patterns_and_risk_packages():
    root = Path(__file__).resolve().parent.parent
    for pkg in ("patterns", "risk"):
        for py_file in (root / "sentinel" / pkg).rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith("sentinel.faces"), (
                        f"{py_file.relative_to(root)} imports {node.module}"
                    )
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("sentinel.faces"), (
                            f"{py_file.relative_to(root)} imports {alias.name}"
                        )


def test_stgcn_quality_gate_thresholds_and_stage_config_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """verify_stgcn_artifact and PatternStage.from_config enforce ST-GCN eval_metrics quality gates."""
    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    model_dir = tmp_path / "models" / "risk"
    model_dir.mkdir(parents=True)

    # 1. Empty eval_metrics rejected when require_eval_metrics=True or thresholds are configured.
    empty_pt = model_dir / "empty_eval.pt"
    empty_pt.write_bytes(b"fake-stgcn-pt-payload-for-quality-gate")
    write_stgcn_manifest(
        empty_pt,
        format="pt",
        provenance="clean_commercial",
        eval_metrics={},
        signing_private_key_pem=priv_pem,
    )
    # Without quality gates enabled, verification succeeds (backward compatible).
    verify_stgcn_artifact(empty_pt, signing_public_key_pem=pub_pem, require_signature=True)

    with pytest.raises(STGCNManifestError, match="eval_metrics is empty"):
        verify_stgcn_artifact(
            empty_pt,
            signing_public_key_pem=pub_pem,
            require_signature=True,
            require_eval_metrics=True,
        )
    with pytest.raises(STGCNManifestError, match="eval_metrics is empty"):
        verify_stgcn_artifact(empty_pt, min_val_pr_auc=0.75)

    # 2. Sub-threshold val_pr_auc and excessive shadow_fpr rejected; passing metrics accepted.
    gated_pt = model_dir / STGCN_PT_FILENAME
    gated_pt.write_bytes(b"fake-stgcn-pt-payload-with-metrics")
    write_stgcn_manifest(
        gated_pt,
        format="pt",
        provenance="clean_commercial",
        eval_metrics={"val_pr_auc": 0.62, "shadow_fpr": 0.08, "val_ece": 0.04},
        signing_private_key_pem=priv_pem,
    )
    with pytest.raises(STGCNManifestError, match="val_pr_auc"):
        verify_stgcn_artifact(
            gated_pt,
            signing_public_key_pem=pub_pem,
            require_signature=True,
            min_val_pr_auc=0.80,
        )
    with pytest.raises(STGCNManifestError, match="shadow_fpr"):
        verify_stgcn_artifact(
            gated_pt,
            signing_public_key_pem=pub_pem,
            require_signature=True,
            max_shadow_fpr=0.05,
        )

    passed = verify_stgcn_artifact(
        gated_pt,
        signing_public_key_pem=pub_pem,
        require_signature=True,
        require_eval_metrics=True,
        min_val_pr_auc=0.60,
        max_shadow_fpr=0.10,
    )
    assert passed.eval_metrics["val_pr_auc"] == pytest.approx(0.62)

    # 3. PatternStage.from_config enforces PatternsConfig quality gates fail-closed.
    pub_file = tmp_path / "stgcn_pub.pem"
    pub_file.write_bytes(pub_pem)

    cfg = SentinelConfig()
    cfg.patterns.enabled = True
    cfg.patterns.stgcn_signing_public_key_path = str(pub_file)
    cfg.patterns.stgcn_require_signature = True
    cfg.patterns.stgcn_require_eval_metrics = True
    cfg.patterns.stgcn_min_val_pr_auc = 0.85  # > 0.62 -> must fail closed!
    cfg.patterns.stgcn_max_shadow_fpr = 0.05  # < 0.08 -> must fail closed!
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.storage.logs_dir = str(tmp_path / "logs")

    class _FakePoseEngine:
        provider = "CUDAExecutionProvider"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr("sentinel.risk.manifest.enet_model_provisioned", lambda _c: False)
    monkeypatch.setattr("sentinel.patterns.manifest.resolve_pose_model", lambda _d: tmp_path / "pose.onnx")
    monkeypatch.setattr("sentinel.patterns.pose.PoseEngine", _FakePoseEngine)

    stage = PatternStage.from_config(cfg, start_worker=False)
    st = stage.status()["stgcn"]
    assert stage.stgcn_forecaster is None
    assert st["active"] is False
    assert st["inactive_reason"] == "quality_gate_failed"
    stage.stop()
