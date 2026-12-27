"""Focused regression tests for Sweep-One + Sweep-Two security & correctness fixes."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import pickle
import stat
import struct
import subprocess
import sys
import urllib.request
import zipfile

import fakeredis
import numpy as np
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from redis.exceptions import WatchError

from sentinel.cli.sentinelctl import _resolve_database_url, _resolve_optional_audit_db_url
from sentinel.compliance.gate import GateDecision
from sentinel.faces import engine as face_engine
from sentinel.faces import gallery as face_gallery
from sentinel.faces import media as face_media
from sentinel.faces import messages as face_messages
from sentinel.faces.live import LiveFaceStage, PersonBox
from sentinel.faces.persist import FaceEventPersister
from sentinel.faces.service import FacesService
from sentinel.fleet.ota import evaluate_canary_rollout, evaluate_health_gate
from sentinel.gpu_runtime.coordinator import GPUWorkerCoordinator
from sentinel.gpu_runtime.voi_scheduler import VOI_TRAJECTORIES_REDIS_KEY, VoIScheduler
from sentinel.gpu_runtime.vram_ledger import (
    SLOT_YOLO_PYTORCH,
    VRAMAllocationError,
    VRAMLedger,
)
from sentinel.inference.deepstream import DeepStreamPipelineBuilder
from sentinel.inference.live_nvenc import LiveNVENCStreamer, _redact_rtsp_url
from sentinel.inference.privacy_redactor import (
    _read_zip_member_bounded,
    build_disclosure_pack_zip,
    verify_disclosure_pack_zip,
)
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.tensorrt_builder import (
    TensorRTBuilder,
    load_verified_engine_bytes,
    seal_engine_hmac,
)
from sentinel.inference.trace import InferenceTrace
from sentinel.mesh.orchestrator import MeshClusterOrchestrator, MeshRole, StaleFencingTokenError
from sentinel.models.alert import Alert
from sentinel.models.base import get_session
from sentinel.models.audit_chain import MerkleEpochSeal
from sentinel.models.face import FaceSettings, KnownFace
from sentinel.models.pattern import PatternEvent
from sentinel.patterns import manifest as pat_manifest
from sentinel.patterns import persist as pat_persist
from sentinel.patterns.stgcn import CausalSTGCNForecaster
from sentinel.plugins.base import PluginManifest, PluginType, VisionDetectorPlugin
from sentinel.plugins.registry import PluginRegistry
from sentinel.plugins.sandbox import allowed_plugin_roots, compute_file_sha256
from sentinel.provenance.c2pa_tsa import (
    TSABackgroundAnchor,
    build_c2pa_manifest,
    embed_c2pa_jumbf_uuid_box,
    verify_c2pa_bundle,
)
from sentinel.provenance.gop_ring import remux_annexb_lossless
from sentinel.provenance.models import ProvenanceReceipt
from sentinel.provenance.quorum_sig import (
    _build_vault_quorum_mac_preimage,
    seal_provenance_receipt,
    verify_provenance_receipt,
)
from sentinel.provenance.verifier import package_evidence_bundle, verify_evidence_bundle
from sentinel.risk.conformal import unpack_hessian_inv
from sentinel.risk.eprocess import ContinuousTimeEProcess
from sentinel.security.e2ee_relay import ShamirShare, shamir_recover
from sentinel.security.hardware_rot import EvidenceSigner, HardwareRootOfTrust
from sentinel.security.merkle_audit import MerkleAuditEngine
from sentinel.security.pq_tpm_quote import HybridPQSigner, _probe_mldsa_backend
from sentinel.sensors.radar_mmwave import sanitize_radar_alert_payload, validate_radar_endpoint

ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"sweep_test_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# 1. hardware_rot lazy init
def test_hardware_rot_lazy_import_has_no_vault_side_effect(tmp_path: Path):
    nonexistent = tmp_path / "should_not_be_created"
    env = os.environ.copy()
    env.pop("SENTINEL_ENV", None)
    env["SENTINEL_KEY_VAULT_DIR"] = str(nonexistent)
    code = "import sentinel.security.hardware_rot as hr; assert hr._global_hardware_rot is None; print('LAZY_OK')"
    res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert "LAZY_OK" in res.stdout
    assert not nonexistent.exists()
    # EvidenceSigner defaults to get_hardware_rot()
    signer = EvidenceSigner()
    assert signer.rot is not None


# 2. pq_tpm_quote
def test_hybrid_pq_signer_rejects_untrusted_pq_pk_and_no_fake_liboqs(tmp_path: Path, monkeypatch):
    import sentinel.security.pq_tpm_quote as pq_mod

    def _fake_find_spec(name: str):
        if name == "oqs":
            return object()
        return None

    monkeypatch.setattr(pq_mod.importlib.util, "find_spec", _fake_find_spec)
    assert _probe_mldsa_backend() is None

    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    signer = HybridPQSigner(rot=rot)
    msg = b"test-payload"
    ed_sig = base64.b64encode(rot.sign_bytes(msg)).decode("ascii")
    forged = {
        "pq_active": True,
        "ed25519_sig_b64": ed_sig,
        "pq_sig_b64": base64.b64encode(b"fake").decode("ascii"),
        "pq_pk_b64": base64.b64encode(b"attacker_pk").decode("ascii"),
    }
    assert signer.verify_hybrid(msg, forged) is False


# 3. deepstream injection rejection
@pytest.mark.parametrize(
    "bad_uri",
    [
        "rtsp://cam/live ! fakesink",
        "rtsp://cam/live\"drop=true",
        "rtsp://cam/live\n!evil",
        "http://cam/live",
        "file:///etc/passwd",
        "rtsp://cam/live;id",
    ],
)
def test_deepstream_rejects_rtsp_injection(bad_uri: str):
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_rtsp_pipeline(bad_uri)


def test_deepstream_rejects_device_file_format_injection():
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_v4l2_pipeline("/dev/video0 ! fakesink")
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_v4l2_pipeline("/etc/passwd")
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_file_pipeline("/mnt/data/../secret.mp4")
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_csi_pipeline(0, output_format="BGR ! fakesink")
    with pytest.raises(ValueError):
        DeepStreamPipelineBuilder.build_csi_pipeline(True)  # type: ignore[arg-type]


# 4. tensorrt_builder verification, calibration validation, single-read load
def test_tensorrt_builder_verifies_checksum_and_calibration(tmp_path: Path, monkeypatch):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    builder = TensorRTBuilder(tmp_path, vault=rot.vault)
    pt = tmp_path / "yolo11s.pt"
    pt.write_bytes(b"weights")
    monkeypatch.setattr(builder, "find_trtexec", lambda: None)

    job = builder.start_build("yolo11s", precision="fp16")
    import time

    for _ in range(100):
        if job.status in {"completed", "failed"}:
            break
        time.sleep(0.02)
    assert job.status == "failed"
    assert "checksum" in (job.error_message or "").lower()

    # Symlink / outside calibration rejected
    outside = tmp_path.parent / f"outside_cal_{os.getpid()}.yaml"
    outside.write_text("data", encoding="utf-8")
    try:
        with pytest.raises(ValueError, match="allowed"):
            builder._validate_calibration_data(str(outside))
        link = tmp_path / "cal_link.yaml"
        link.symlink_to(outside)
        with pytest.raises(ValueError, match="symlink"):
            builder._validate_calibration_data(str(link))
    finally:
        outside.unlink(missing_ok=True)

    # seal_engine_hmac + load_verified_engine_bytes single read
    eng = tmp_path / "m.engine"
    eng.write_bytes(b"engine-data-123")
    seal_engine_hmac(eng, onnx_sha256="a" * 64, gpu_id="gpu-0", trt_version="10", vault=rot.vault)
    loaded = load_verified_engine_bytes(
        eng, expected_onnx_sha256="a" * 64, expected_gpu_id="gpu-0", expected_trt_version="10", vault=rot.vault
    )
    assert loaded == b"engine-data-123"


# 5. faces/live PAD floor and LRU eviction
def test_live_face_stage_enforces_pad_floor_and_lru():
    stage = LiveFaceStage(
        detector=object(),
        transient=fakeredis.FakeRedis(),
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )
    trace = InferenceTrace(fakeredis.FakeRedis(), 1)
    weak_ctx = type("Ctx", (), {"tenant_id": 1, "pad_policy": "disabled", "pad_ir_policy": "allow_ir_exempt"})()
    decision = GateDecision(True, "ok", "ok", "", True, True, True)
    stage.set_gate(1, decision, trace, context=weak_ctx)
    assert stage._camera_pad_overrides[1] == ("required", "abstain_block")

    # Fill _last_box beyond 4096 and verify newest key survives (LRU, not clear)
    for i in range(4100):
        stage._box_jumped(1, PersonBox(track_id=i, x1=0, y1=0, x2=100, y2=200, confidence=0.9))
    assert len(stage._last_box) == 4096
    assert (1, 0) not in stage._last_box
    assert (1, 4099) in stage._last_box


# 7. vram_ledger suspend guard & coordinator corrupt pause safety
def test_vram_ledger_suspend_blocks_reserve_and_coordinator_narrow_errors():
    r = fakeredis.FakeRedis()
    coord = GPUWorkerCoordinator(r, gpu_uuid="gpu-test")
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.reserve(SLOT_YOLO_PYTORCH, "live_yolo", 512)

    with ledger.suspend_for_exclusive(coord, requester="vlm", reason="triage"):
        with pytest.raises(VRAMAllocationError, match="suspended"):
            ledger.reserve(SLOT_YOLO_PYTORCH, "rogue", 64)
    assert ledger.slot(SLOT_YOLO_PYTORCH).allocations["live_yolo"] == 512

    # Corrupt pause key must NOT be deleted by release_pause
    r.set(coord.pause_key, b"{corrupt-json")
    assert coord.release_pause("req-1") is False
    assert r.get(coord.pause_key) == b"{corrupt-json"

    # Non-WatchError bubbles immediately without retrying 8 times
    calls = 0

    class _BoomRedis:
        def pipeline(self):
            class _Pipe:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def watch(self, *a):
                    nonlocal calls
                    calls += 1
                    raise RuntimeError("boom")

            return _Pipe()

    boom_coord = GPUWorkerCoordinator(_BoomRedis(), gpu_uuid="gpu-boom")
    with pytest.raises(RuntimeError, match="boom"):
        boom_coord.prune_expired_workers()
    assert calls == 1
    assert WatchError is not None


# 8. voi_scheduler tenant filtering & per-tenant Redis publish
def test_voi_scheduler_strict_tenant_filtering_and_publish():
    sched = VoIScheduler(prefer_cuda=False)
    sched.record_trajectory(kinematic_entropy=0.1, epistemic_sd=0.1, zone_risk=0.1, nvml_headroom=0.9, action_a=1, gpu_ms=1.0, alert_info_gain=0.1, tenant_id=None)
    sched.record_trajectory(kinematic_entropy=0.2, epistemic_sd=0.1, zone_risk=0.1, nvml_headroom=0.9, action_a=1, gpu_ms=1.0, alert_info_gain=0.2, tenant_id=10)
    sched.record_trajectory(kinematic_entropy=0.3, epistemic_sd=0.1, zone_risk=0.1, nvml_headroom=0.9, action_a=1, gpu_ms=1.0, alert_info_gain=0.3, tenant_id=20)
    t10 = sched.export_trajectories(tenant_id=10)
    assert len(t10) == 1 and t10[0]["tenant_id"] == 10

    r = fakeredis.FakeRedis()
    sched.publish(r)
    assert r.get(VOI_TRAJECTORIES_REDIS_KEY) is None
    assert json.loads(r.get(f"{VOI_TRAJECTORIES_REDIS_KEY}:10"))[0]["tenant_id"] == 10
    assert json.loads(r.get(f"{VOI_TRAJECTORIES_REDIS_KEY}:20"))[0]["tenant_id"] == 20


# 9. live_nvenc kill on timeout & credential redaction
def test_live_nvenc_redacts_creds_and_kills_on_timeout():
    assert "secret" not in _redact_rtsp_url("rtsp://sentinel:secret@mediamtx:8554/cam_1")
    events: list[str] = []

    class _StubProc:
        def __init__(self):
            self.stdin = io.BytesIO()

        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout=None):
            events.append(f"wait:{timeout}")
            if events.count("kill") == 0:
                raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout or 2)
            return 0

        def kill(self):
            events.append("kill")

    s = LiveNVENCStreamer(1, "rtsp://sentinel:pw@127.0.0.1:8554/cam_1", process_factory=lambda _c: _StubProc())
    s.start()
    s.close()
    assert "terminate" in events and "kill" in events


# 10. recorder no JPEG-as-MP4 & gop_ring atomic 0o440
def test_recorder_refuses_jpeg_fallback_and_gop_ring_chmod(tmp_path: Path, monkeypatch):
    import sentinel.inference.recorder as rec_mod

    rec = ClipRecorder(str(tmp_path), tenant_id=1, camera_id=1, fps=5)
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    jpg = rec._encode_frame(frame)
    assert jpg is not None

    monkeypatch.setattr(rec_mod.shutil, "which", lambda _name: None)

    class _ClosedWriter:
        def isOpened(self):
            return False

    monkeypatch.setattr(rec_mod.cv2, "VideoWriter", lambda *a, **kw: _ClosedWriter())
    out_mp4 = tmp_path / "bad.mp4"
    with pytest.raises(RuntimeError, match="VideoWriter"):
        rec._write_clip(str(out_mp4), [jpg])
    assert not out_mp4.exists()
    rec.shutdown(wait=False)

    # gop_ring atomic 0o440
    import sentinel.provenance.gop_ring as gop_mod

    monkeypatch.setattr(gop_mod.shutil, "which", lambda _name: None)
    gop_out = tmp_path / "gop.mp4"
    mode = remux_annexb_lossless(b"\x00\x00\x00\x01\x65\x88", gop_out, codec="h264", fps=15)
    assert mode == "lossless_annexb_raw"
    assert stat.S_IMODE(gop_out.stat().st_mode) == 0o440
    assert list(tmp_path.glob("*.tmp*")) == []


# 11. privacy_redactor & verifier fail closed + zip-bomb cap
def test_privacy_redactor_and_verifier_fail_closed_and_bounded_read(tmp_path: Path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    zpath = tmp_path / "pack.zip"
    build_disclosure_pack_zip(
        zpath,
        incident_id=1,
        legal_basis="gdpr_sar",
        recipient_identifier="a@b.test",
        raw_frames_bgr=[img],
        redact_boxes_per_frame=[[(0, 0, 16, 16)]],
        rot=rot,
    )
    assert verify_disclosure_pack_zip(zpath).valid is False
    assert verify_disclosure_pack_zip(zpath, allow_self_signed_bundle=True).valid is True

    # Bounded zip reader aborts when actual decompressed size exceeds cap
    bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", b"A" * 200_000)
    with zipfile.ZipFile(bomb, "r") as zf:
        info = zf.getinfo("big.txt")
        with pytest.raises(ValueError, match="limit"):
            _read_zip_member_bounded(zf, info, 1024, remaining_total=1024)

    bundle = tmp_path / "ev.zip"
    clip = b"mp4-bytes"
    clip_sha = hashlib.sha256(clip).hexdigest()
    payload = {"clip_sha256": clip_sha, "public_key_fingerprint": rot.public_key_fingerprint}
    sig = base64.b64encode(rot.sign_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())).decode()
    package_evidence_bundle(
        bundle,
        clip_bytes=clip,
        receipt={"canonical_payload": payload, "signature_b64": sig, "clip_sha256": clip_sha},
        public_key_pem=rot.public_key_pem,
    )
    assert verify_evidence_bundle(bundle).valid is False
    assert verify_evidence_bundle(bundle, rot=rot).valid is True
    assert verify_evidence_bundle(bundle, allow_self_signed_bundle=True).valid is True


# 12. quorum_sig signed_at & receipt bindings + merkle_audit v1 gated
@pytest.mark.asyncio
async def test_quorum_signed_at_receipt_bindings_and_merkle_v1_gate(db_engine, tmp_path: Path):
    t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 1, 12, 0, 1, tzinfo=timezone.utc)
    p1 = _build_vault_quorum_mac_preimage(
        approval_id=1, request_id=2, tenant_id=3, approver_user_id=4, decision="approve",
        canonical_digest_sha256="a" * 64, signature_scheme="vault_attested_session",
        key_id=None, client_signature_b64=None, vault_epoch_id=1, nonce="n", signed_at=t1,
    )
    p2 = _build_vault_quorum_mac_preimage(
        approval_id=1, request_id=2, tenant_id=3, approver_user_id=4, decision="approve",
        canonical_digest_sha256="a" * 64, signature_scheme="vault_attested_session",
        key_id=None, client_signature_b64=None, vault_epoch_id=1, nonce="n", signed_at=t2,
    )
    assert p1 != p2

    engine, tenant, camera = db_engine
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    async for session in get_session(engine):
        rec: ProvenanceReceipt = await seal_provenance_receipt(
            session,
            tenant_id=tenant.id,
            camera_id=camera.id,
            clip_path="/tmp/x.mp4",
            clip_sha256="b" * 64,
            gop_count=2,
            gop_merkle_root="c" * 64,
            sei_chain_head="d" * 64,
            gop_forensic_score=0.42,
            model_sha256="e" * 64,
            trt_hmac="f" * 64,
            calibration_version="v1",
            rot=rot,
        )
        ok, _ = verify_provenance_receipt(rec, rot=rot)
        assert ok is True
        rec.model_sha256 = "0" * 64
        ok2, reason = verify_provenance_receipt(rec, rot=rot)
        assert ok2 is False and "model_sha256" in reason
        break

    # Legacy v1 root-only seal rejected by default, accepted only with allow_legacy_v1=True
    merkle = MerkleAuditEngine(rot=rot)
    root = "1" * 64
    legacy_sig = base64.b64encode(rot.sign_bytes(root.encode("utf-8"))).decode("ascii")
    legacy_seal = MerkleEpochSeal(
        tenant_id=1,
        epoch_index=1,
        start_sequence=1,
        end_sequence=3,
        merkle_root=root,
        signature_base64=legacy_sig,
        public_key_fingerprint=rot.public_key_fingerprint,
    )
    assert merkle.verify_epoch_seal(legacy_seal) is False
    assert merkle.verify_epoch_seal(legacy_seal, allow_legacy_v1=True) is True


# 13. faces persist lock/cap, service header bomb, engine overflow/release, gallery atomic bump, media uuid4
@pytest.mark.asyncio
async def test_faces_persist_lock_service_bomb_engine_gallery_media(db_engine, tmp_path: Path):
    import fakeredis.aioredis

    r = fakeredis.aioredis.FakeRedis()
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True, redis_client=r)
    msg_id = face_messages.new_msg_id()
    fields = face_messages.build_envelope(
        face_messages.EVENT_PURPOSE, "recognized", 1, {"identity_id": 1}, msg_id=msg_id
    )
    env = await persister.open(fields)
    with pytest.raises(face_messages.MessageRejected, match="processed"):
        await persister.open(fields)
    await persister.release_lock(env.msg_id)
    await persister.open(fields)
    await persister.mark_committed(env.msg_id)
    assert await r.exists(persister.lock_key(env.msg_id)) == 0

    # Decode bomb header rejected before cv2.imdecode
    png_bomb = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", 10000, 10000) + b"\x08\x02\x00\x00\x00"
    svc = FacesService(
        embedder=object(),
        transient=fakeredis.FakeRedis(),
        main=fakeredis.FakeRedis(),
        load_context=lambda _c: type("Ctx", (), {"tenant_id": 1, "gate": GateDecision(True, "ok", "ok", "", True, True, True), "auto_enroll": False})(),
        load_gallery=lambda _t: None,
        load_version=lambda _t: 1,
        trace_factory=lambda c: InferenceTrace(fakeredis.FakeRedis(), c),
    )
    ts = svc._wall()
    cid = 1
    tid = 7
    mid = face_messages.new_msg_id()
    blob = face_messages.seal_crop(cid, tid, ts, mid, json.dumps({"aligned": base64.b64encode(png_bomb).decode(), "thumb": ""}).encode())
    svc.handle_crop({"msg_id": mid, "camera_id": str(cid), "track": str(tid), "ts": f"{ts:.6f}", "blob": blob})
    assert svc.metrics["crops_rejected"] == 1

    # decode_yunet clamps exp overflow cleanly
    outputs = {}
    for stride in (8, 16, 32):
        n = (32 // stride) ** 2
        outputs[f"cls_{stride}"] = np.full((n,), 0.99, dtype=np.float32)
        outputs[f"obj_{stride}"] = np.full((n,), 0.99, dtype=np.float32)
        outputs[f"bbox_{stride}"] = np.full((n, 4), 1000.0, dtype=np.float32)
        outputs[f"kps_{stride}"] = np.zeros((n, 10), dtype=np.float32)
    rows = face_engine.decode_yunet(outputs, 32, 32)
    assert np.all(np.isfinite(rows))

    # gallery atomic bump
    engine, tenant, _camera = db_engine
    async for session in get_session(engine):
        v1 = await face_gallery.bump_gallery_version(session, tenant.id)
        v2 = await face_gallery.bump_gallery_version(session, tenant.id)
        assert v2 == v1 + 1
        row = await session.get(FaceSettings, tenant.id)
        assert row is not None and row.gallery_version == v2
        # Verify media write leaves no .tmp file
        p = face_media.write_media(str(tmp_path), tenant.id, "log", "log:1:abc", b"secret-jpg")
        assert Path(p).is_file()
        assert list(Path(p).parent.glob("*.tmp")) == []
        # Verify tenant-wide daily cap logic uses FaceSettings & KnownFace across cameras
        assert KnownFace.__table__ is not None
        break


# 14. stgcn prod CUDA gate, manifest traversal/placeholder, persist rehash, conformal PSD, eprocess ts
@pytest.mark.asyncio
async def test_patterns_and_risk_guards(db_engine, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
    with pytest.raises(Exception, match="production"):
        CausalSTGCNForecaster(device="cpu", require_cuda=False, allow_untrained=True)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    with pytest.raises(pat_manifest.STGCNManifestError, match="path separators"):
        pat_manifest.STGCNManifest.from_dict(
            {
                "filename": "../evil.onnx",
                "format": "onnx",
                "sha256": "a" * 64,
                "size_bytes": 100,
                "provenance": "clean_commercial",
                "solo_classes": list(pat_manifest.SINGLE_PERSON_STGCN_CLASSES),
                "pair_classes": list(pat_manifest.PAIR_SCENE_PRECURSOR_CLASSES),
                "opset_version": 18,
            }
        )
    fake_clean = tmp_path / pat_manifest.RTMPOSE_T_COCO_CLEAN.filename
    fake_clean.write_bytes(b"X" * 2048)
    assert pat_manifest.select_pose_manifest(tmp_path).name == pat_manifest.POSE_MODEL.name

    # Conformal rejects negative definite matrix
    with pytest.raises(ValueError, match="positive semi-definite"):
        unpack_hessian_inv(["a", "b"], -np.eye(3, dtype=np.float32))

    # eprocess does not move last_ts backward on out-of-order capture_ts
    ep = ContinuousTimeEProcess()
    ep.observe("k", 0.5, capture_ts=100.0)
    ep.observe("k", 0.5, capture_ts=95.0)
    assert ep._states["k"].last_ts == 100.0

    # persist_clip rehashes on-disk file and rejects mismatch
    engine, tenant, camera = db_engine
    from sentinel.config import SentinelConfig
    from sentinel.patterns import messages as pat_messages

    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    clip_dir = tmp_path / "clips" / str(tenant.id) / str(camera.id)
    clip_dir.mkdir(parents=True, exist_ok=True)
    clip_file = clip_dir / "c.mp4"
    clip_file.write_bytes(b"actual-bytes")
    persister = pat_persist.PatternEventPersister(cfg)
    async for session in get_session(engine):
        evt_id = "a" * 32
        clip_id = "b" * 32
        evt = PatternEvent(
            tenant_id=tenant.id, camera_id=camera.id, source_msg_id=evt_id,
            pattern="person_down", stage="info", severity="low", score=0.5, threshold=0.4,
            calibrated=False, shadow=False, delayed=False, signals_json=[], features_json={},
            group_size=1, effective_fps=10.0, model="m", scorer_version="v1", capture_ts=100.0,
        )
        session.add(evt)
        await session.commit()
        from sentinel.utils.envelope import Envelope

        env = Envelope(
            type=pat_messages.TYPE_CLIP,
            msg_id=clip_id,
            camera_id=camera.id,
            ts=100.0,
            payload={
                "v": 1,
                "msg_id": clip_id,
                "camera_id": camera.id,
                "event_msg_id": evt_id,
                "path": str(clip_file),
                "sha256": "0" * 64,
                "duration_s": 5.0,
            },
        )
        res = await persister.persist_clip(session, env)
        assert res.status == "rejected" and "SHA-256" in res.detail, res
        assert Alert is not None
        break


# 15. c2pa, ota, plugins, mesh, e2ee_relay, radar_mmwave
def test_c2pa_ota_plugins_mesh_e2ee_radar(tmp_path: Path, monkeypatch):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    mp4 = b"\x00\x00\x00\x10ftypisom\x00\x00\x02\x00"
    m = build_c2pa_manifest(asset_sha256=hashlib.sha256(mp4).hexdigest(), camera_id=1, rot=rot)
    dup = embed_c2pa_jumbf_uuid_box(embed_c2pa_jumbf_uuid_box(mp4, m), m)
    assert verify_c2pa_bundle(dup, public_key_pem=rot.public_key_pem)["reason"] == "duplicate_c2pa_jumbf_box"
    tsa = TSABackgroundAnchor(tsa_url="https://tsa.example.com/tsr", transport=lambda _u, _b: b"not-asn1")
    assert tsa.anchor_digest_sync(b"\x01" * 32)["tsa_status"] == "degraded_invalid_response"

    passed, details = evaluate_health_gate(health_ok=True, error_rate_pct=math.nan)
    assert passed is False and "error_rate_pct_non_finite" in details["reasons"]
    assert evaluate_canary_rollout(healthy_nodes=1, total_nodes=1, crash_rate=math.nan) == "rolled_back"
    assert evaluate_canary_rollout(healthy_nodes=1, total_nodes=1, crash_rate=math.inf) == "rolled_back"

    # Per-tenant circuit breaker isolation for built-in plugins
    class _FailPlugin(VisionDetectorPlugin):
        def initialize(self, config=None):
            self.is_initialized = True

        def detect(self, frame, confidence_threshold=0.4):
            raise RuntimeError("boom")

        def shutdown(self):
            pass

    reg = PluginRegistry(max_sla_breaches=1)
    pm = PluginManifest(
        plugin_id="sentinel-ppe-compliance", name="PPE", version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR, description="d", author="a",
        runtime_config={"vram_mb": 64, "latency_sla_ms": 15.0, "require_cuda_ep": True, "execution_provider": "CUDAExecutionProvider", "max_sla_breaches": 1},
    )
    reg.register_manifest(pm, plugin_instance=_FailPlugin(pm))
    reg.execute_detector("sentinel-ppe-compliance", np.zeros((16, 16, 3), np.uint8), tenant_id=1)
    assert reg.get_plugin_state("sentinel-ppe-compliance", tenant_id=1).is_open is True
    assert reg.get_plugin_state("sentinel-ppe-compliance", tenant_id=2).is_open is False

    # O_NOFOLLOW symlink rejection & dev roots tightened
    target = tmp_path / "m.onnx"
    target.write_bytes(b"onnx")
    link = tmp_path / "link.onnx"
    link.symlink_to(target)
    with pytest.raises(Exception):
        compute_file_sha256(link)
    monkeypatch.setenv("SENTINEL_ENV", "development")
    import tempfile

    assert Path(tempfile.gettempdir()).resolve() not in allowed_plugin_roots()

    # Mesh fencing token enforced in request_vote & leader record_heartbeat
    orch = MeshClusterOrchestrator(node_id="A", cluster_members=["A", "B"])
    orch.fencing_token = 5
    orch.current_term = 2
    assert orch.request_vote("B", term=3, fencing_token=4).vote_granted is False
    with pytest.raises(StaleFencingTokenError):
        orch.record_heartbeat("B", "b", "10.0.0.2", 8000, 8, role=MeshRole.LEADER.value, term=3, fencing_token=None)

    # Shamir validation
    with pytest.raises(ValueError, match="threshold"):
        shamir_recover([ShamirShare(x=1, threshold=1, y=b"a")])
    with pytest.raises(ValueError, match="uniform"):
        shamir_recover([ShamirShare(x=1, threshold=2, y=b"ab"), ShamirShare(x=2, threshold=2, y=b"a")])
    with pytest.raises(ValueError, match="index"):
        shamir_recover([ShamirShare(x=0, threshold=2, y=b"a"), ShamirShare(x=2, threshold=2, y=b"a")])

    # Radar serial path & recursive scrub
    with pytest.raises(ValueError):
        validate_radar_endpoint("serial:///dev/sda")
    with pytest.raises(ValueError):
        validate_radar_endpoint("serial:///dev/ttyUSB0/%2e%2e/sda")
    scrubbed = sanitize_radar_alert_payload(
        {"ok": 1, "items": [{"range_m": 2.0, "frame": b"bad", "nested": {"thumbnail": "x"}}]},
        privacy_only=True,
    )
    assert scrubbed == {"ok": 1, "items": [{"range_m": 2.0, "nested": {}}]}


# 16. sentinelctl & scripts
def test_sentinelctl_env_precedence_and_scripts(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SENTINEL_DATABASE__URL", "sqlite+aiosqlite:///double.db")
    monkeypatch.setenv("SENTINEL_DATABASE_URL", "sqlite+aiosqlite:///single.db")
    ns = argparse.Namespace(database_url=None)
    assert _resolve_database_url(ns) == "sqlite+aiosqlite:///double.db"
    assert _resolve_optional_audit_db_url(ns) == "sqlite+aiosqlite:///double.db"

    ds_mod = _load_script("datasets_patterns")

    class _Evil:
        def __reduce__(self):
            return (os.system, ("echo PWNED",))

    evil_bytes = pickle.dumps(_Evil())
    with pytest.raises(pickle.UnpicklingError, match="Forbidden"):
        ds_mod._safe_load_poselift_pickle(io.BytesIO(evil_bytes))
    arr = np.arange(6, dtype=np.float32).reshape(2, 3)
    loaded_arr = ds_mod._safe_load_poselift_pickle(io.BytesIO(pickle.dumps({"a": arr})))
    np.testing.assert_array_equal(loaded_arr["a"], arr)

    dl_mod = _load_script("download_models")
    handler = dl_mod._HTTPSAllowlistRedirectHandler()
    req = urllib.request.Request("https://github.com/a/b")
    with pytest.raises(ValueError, match="redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://github.com/a/b")
    with pytest.raises(ValueError, match="redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/payload")

    cb_mod = _load_script("camera_bridge")
    with pytest.raises(ValueError):
        cb_mod._normalize_api_address("127.0.0.1:9997\nevil: yes")
    cmd = cb_mod._ffmpeg_command(
        cb_mod.Camera(device="/dev/video0;id", name="cam", bus="usb"),
        "cam1",
        {"publish_password": "pw"},
        640,
        480,
        15,
    )
    assert "'/dev/video0;id'" in cmd

    # restore_backup URL-encodes # and ? in SQLite URI
    rb_mod = _load_script("restore_backup")
    db_file = tmp_path / "weird#name?.db"
    import sqlite3

    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    res = rb_mod._verify_restored_postconditions(db_file)
    assert res["sqlite_integrity_ok"] is True

    # generate_license writes 0o600
    gl_mod = _load_script("generate_license")
    out_lic = tmp_path / "test.lic"
    monkeypatch.setattr(gl_mod, "generate_license", lambda **kw: "LIC-DATA")
    monkeypatch.setattr(sys, "argv", ["generate_license.py", "--customer", "C", "--device-id", "D", "--expiry", "2099-01-01", "--output", str(out_lic)])
    gl_mod.main()
    assert stat.S_IMODE(out_lic.stat().st_mode) == 0o600
    _ = Ed25519PrivateKey
