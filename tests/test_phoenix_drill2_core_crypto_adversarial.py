"""Phoenix Drill #2 (250% Depth) — Adversarial Core, GPU Bus, Crypto RoT & Backup Regression Suite."""

from __future__ import annotations

import hashlib
import secrets
import shutil
import threading
import time
from pathlib import Path
from unittest.mock import patch

import fakeredis.aioredis
import numpy as np
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.alert_worker import (
    finalize_clip,
    persist_alert,
)
from sentinel.config import SentinelConfig
from sentinel.faces.persist import FaceEventPersister
from sentinel.gpu_runtime.nvml_governor import NVML_PID_REDIS_KEY
from sentinel.migrations.runner import run_migrations
from sentinel.models.base import Base, get_engine
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.patterns.pose import PoseEngine
from sentinel.provenance.gop_ring import (
    GOPRingBuffer,
    _mp4_boxes_to_annexb,
    inject_gop_sei_chain,
    remux_annexb_lossless,
    verify_gop_sei_chain,
)
from sentinel.provenance.key_vault import KeyVault
from sentinel.provenance.models import ensure_provenance_tables
from sentinel.provenance.quorum_sig import (
    seal_provenance_receipt,
    verify_provenance_receipt,
)
from sentinel.security.merkle_audit import MerkleTree
from sentinel.storage.s3_archiver import S3ArchivalEngine
from sentinel.utils.security import encrypt_value, get_device_key
from sentinel.watchdog.recovery import create_backup, restore_backup


def _make_synthetic_h264_gops(count: int = 3) -> list[tuple[bytes, float, int, int]]:
    sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e\x9a\x74\x05\x01\xed\x08\x00\x00"
    pps = b"\x00\x00\x00\x01\x68\xce\x3c\x80"
    idr = b"\x00\x00\x00\x01\x65\x88\x84\x21\xa0" + b"\x11" * 96
    pframe = b"\x00\x00\x00\x01\x41\x9a\x22\x10" + b"\x22" * 48
    out: list[tuple[bytes, float, int, int]] = []
    for idx in range(count):
        base_ns = (idx + 1) * 1_000_000_000
        out.append((sps + pps + idr, idx * 1.0, base_ns, 0x1000 + idx * 2))
        out.append((pframe, idx * 1.0 + 0.04, base_ns + 40_000_000, 0x1000 + idx * 2 + 1))
    return out


async def _setup_db():
    engine = get_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_provenance_tables(engine)
    return engine


def test_pose_engine_handles_zero_crops_cleanly() -> None:
    """F-01 / zero-crop regression: PoseEngine.infer handles empty crop batches without IndexError."""
    engine = PoseEngine.__new__(PoseEngine)
    engine._available = True
    engine._reason = None
    x_out, y_out = engine.infer(np.zeros((0, 3, 256, 192), dtype=np.float32))
    assert x_out.shape[0] == 0 and y_out.shape[0] == 0


def test_gpu_tensor_bus_ring_and_lock_if_cuda_available() -> None:
    """Verify GPURoiTensorBus 2-slot frame ring thread safety when CUDA is available."""
    try:
        import torch

        if not torch.cuda.is_available():
            pytest.skip("CUDA device not attached in CPU CI container")
    except Exception:
        pytest.skip("Torch/CUDA unavailable")

    from sentinel.gpu_runtime.tensor_bus import GPURoiTensorBus
    from sentinel.gpu_runtime.vram_ledger import VRAMLedger

    ledger = VRAMLedger()
    bus = GPURoiTensorBus(device_index=0, vram_ledger=ledger, max_cameras=2)
    try:
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        errors: list[Exception] = []

        def _writer() -> None:
            try:
                for i in range(1, 20):
                    bus.upload_frame_bgr(1, frame, seq=i)
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=_writer)
        t.start()
        t.join(timeout=10)
        assert not errors
    finally:
        bus.shutdown()


@pytest.mark.asyncio
async def test_face_persister_post_commit_nonce_and_orphan_clip_finalize_retry(tmp_path: Path) -> None:
    """F-05 & F-06: Nonces only mark committed post-commit; orphan clips recover cleanly."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    persister = FaceEventPersister(
        faces_dir=str(tmp_path / "faces"),
        faces_enabled=True,
        redis_client=fake_redis,
    )
    msg_id = "1700000000000-0"
    assert await fake_redis.get(persister.seen_key(msg_id)) is None
    await persister.mark_committed(msg_id)
    assert await fake_redis.get(persister.seen_key(msg_id)) == "1"

    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    cfg.redis.url = "redis://127.0.0.1:1/0"
    engine = await _setup_db()
    try:
        sf = async_sessionmaker(engine, expire_on_commit=False)
        async with sf() as session:
            t = Tenant(name="ClipT", slug="clip-" + secrets.token_hex(4))
            session.add(t)
            await session.flush()
            cam = Camera(
                tenant_id=t.id,
                name="Cam",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.99:554/live",
            )
            session.add(cam)
            await session.commit()
            tid, cam_id = t.id, cam.id

        src_id = secrets.token_hex(16)
        clip_path = tmp_path / "clips" / str(tid) / str(cam_id) / "clip.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"mp4bytes")
        clip_payload = {
            "event_kind": "clip_finalized",
            "source_event_id": src_id,
            "tenant_id": tid,
            "camera_id": cam_id,
            "clip_path": str(clip_path),
            "duration_s": 4.0,
            "size_bytes": 8,
            "sha256": hashlib.sha256(b"mp4bytes").hexdigest(),
        }
        # Orphan clip_finalized arrives BEFORE parent Alert -> raises LookupError (retryable)
        with pytest.raises(LookupError):
            await finalize_clip(engine, clip_payload, cfg)

        alert_payload = {
            "source_event_id": src_id,
            "tenant_id": tid,
            "camera_id": cam_id,
            "alert_type": "intrusion",
            "severity": "high",
            "confidence": 0.91,
            "clip_path": str(clip_path),
            "timestamp": time.time(),
        }
        alert_id, created = await persist_alert(
            engine, alert_payload, source_event_id=src_id, config=cfg
        )
        assert alert_id is not None and created is True
        assert await finalize_clip(engine, clip_payload, cfg) is True
    finally:
        await engine.dispose()
        await fake_redis.aclose()


def test_watchdog_nvml_publish_preserves_inference_pid() -> None:
    """F-03: Watchdog preserves inference's sentinel:control:nvml_pid when gpu_temp_c is None."""
    import json
    from types import SimpleNamespace
    import fakeredis
    from sentinel.watchdog import runner as watchdog_runner

    sync_redis = fakeredis.FakeRedis(decode_responses=False)
    stop_event = threading.Event()
    seeded_payload = json.dumps({"temp_c": 61.5, "emergency_cutoff": False}).encode("utf-8")
    sync_redis.set(NVML_PID_REDIS_KEY, seeded_payload)

    fake_health = SimpleNamespace(
        cpu_percent=12.0,
        memory_percent=35.0,
        memory_used_mb=2048.0,
        disk_percent=20.0,
        disk_used_gb=50.0,
        gpu_temp_c=None,
        cpu_temp_c=45.0,
        uptime_seconds=120.0,
    )

    def _health_and_stop():
        stop_event.set()
        return fake_health

    try:
        with (
            patch("redis.Redis.from_url", return_value=sync_redis),
            patch.object(watchdog_runner, "get_system_health", side_effect=_health_and_stop),
            patch.object(watchdog_runner, "BACKUP_HOUR", -1),
        ):
            watchdog_runner.run_watchdog(stop_event=stop_event)

        assert sync_redis.get(NVML_PID_REDIS_KEY) == seeded_payload
        raw_health = sync_redis.get("sentinel:health")
        assert raw_health is not None and json.loads(raw_health)["gpu_temp_c"] == 61.5
    finally:
        sync_redis.close()


def test_mp4_gop_box_extraction_and_single_byte_tamper_fails_closed(tmp_path: Path) -> None:
    """C-2 & C-3: ISO-BMFF MP4 box -> Annex-B extraction verifies authentic clips & rejects 1-byte splice."""
    import subprocess
    from sentinel.provenance.gop_ring import parse_annexb_nals

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not installed in container")
    raw_h264 = tmp_path / "src.h264"
    gen = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=64x64:r=10:d=0.4",
            "-c:v",
            "libx264",
            "-g",
            "2",
            "-bf",
            "0",
            "-f",
            "h264",
            str(raw_h264),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if gen.returncode != 0 or not raw_h264.is_file():
        pytest.skip("ffmpeg libx264 encoder unavailable in container")

    ring = GOPRingBuffer(camera_id=42, pre_roll_seconds=5.0)
    raw_bytes = raw_h264.read_bytes()
    sps_pps = b""
    pts_idx = 0
    for nt, framed in parse_annexb_nals(raw_bytes):
        if nt in (7, 8):
            sps_pps += framed
        elif nt in (1, 5):
            pkt = (sps_pps + framed) if nt == 5 else framed
            base_ns = (pts_idx + 1) * 100_000_000
            ring.push_annexb_packet(pkt, pts_s=pts_idx * 0.1, monotonic_pts_ns=base_ns, dhash64=0x2000 + pts_idx)
            pts_idx += 1
    ring.flush_open_gop()
    chained = inject_gop_sei_chain(ring.snapshot_pre_roll(), camera_id=42)
    mp4_path = tmp_path / "sealed_test.mp4"
    remux_mode = remux_annexb_lossless(chained.annexb_bytes, mp4_path, codec="h264", fps=10)
    assert remux_mode == "lossless_mp4_remux"
    mp4_bytes = mp4_path.read_bytes()

    annexb_out = _mp4_boxes_to_annexb(mp4_bytes, codec="h264")
    assert annexb_out is not None and len(annexb_out) > 32
    ver = verify_gop_sei_chain(mp4_bytes, expected_camera_id=42, codec="h264")
    assert ver.valid is True
    assert ver.gop_count >= 1

    # Flip 1 byte near middle of mdat slice payload -> fail closed
    mdat_idx = mp4_bytes.find(b"mdat")
    assert mdat_idx > 0
    tampered = bytearray(mp4_bytes)
    flip_pos = min(len(tampered) - 4, mdat_idx + 24)
    tampered[flip_pos] ^= 0x55
    ver_bad = verify_gop_sei_chain(bytes(tampered), expected_camera_id=42, codec="h264")
    assert ver_bad.valid is False
    assert ver_bad.reason


@pytest.mark.asyncio
async def test_provenance_receipt_sql_column_tamper_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-4: verify_provenance_receipt detects SQL column tampering against signed manifest_json."""
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "vault"))
    engine = await _setup_db()
    try:
        clip_path = tmp_path / "clip.mp4"
        clip_path.write_bytes(b"real-video-bytes-123")
        sha = hashlib.sha256(b"real-video-bytes-123").hexdigest()
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            t = Tenant(name="ProvT", slug="prov-" + secrets.token_hex(4))
            session.add(t)
            await session.flush()
            cam = Camera(
                tenant_id=t.id,
                name="ProvCam",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.77:554/live",
            )
            session.add(cam)
            await session.commit()
            receipt = await seal_provenance_receipt(
                session,
                tenant_id=t.id,
                camera_id=cam.id,
                clip_path=str(clip_path),
                clip_sha256=sha,
                gop_count=3,
                gop_merkle_root="a" * 64,
                sei_chain_head="b" * 64,
            )
            await session.commit()
            ok_rc, _msg_rc = verify_provenance_receipt(receipt)
            assert ok_rc is True

            # Tamper SQL column without resigning
            receipt.clip_sha256 = "f" * 64
            bad_rc, _bad_msg = verify_provenance_receipt(receipt)
            assert bad_rc is False
    finally:
        await engine.dispose()


def test_key_vault_multiprocess_mtime_sync_and_merkle_rfc6962(tmp_path: Path) -> None:
    """H-7 & L-3: Multi-process KeyVault detects mtime rotation; RFC 6962 domain separation blocks 2nd-preimage."""
    vault_dir = tmp_path / "kv"
    v1 = KeyVault(vault_dir)
    v2 = KeyVault(vault_dir)
    rec1 = v1.rotate_epoch()
    # Second instance detects on-disk mtime change and sees rec1
    v2_epochs = v2.list_epochs()
    assert any(e.epoch_id == rec1.epoch_id for e in v2_epochs)
    epoch_id, sig, _fp = v1.sign_with_epoch(b"payload")
    assert epoch_id >= rec1.epoch_id
    assert len(sig) == 64

    # RFC 6962 0x00 / 0x01 domain separation & odd-leaf promotion without duplicate-pair collision
    leaves_odd = [hashlib.sha256(f"leaf-{i}".encode()).hexdigest() for i in range(3)]
    tree_odd = MerkleTree(leaves_odd)
    proof_2 = tree_odd.get_proof(2)
    assert MerkleTree.verify_proof(leaves_odd[2], proof_2, tree_odd.root) is True
    # Duplicating the last leaf must yield a DIFFERENT root (CVE-2012-2459 mitigation)
    tree_dup = MerkleTree(leaves_odd + [leaves_odd[-1]])
    assert tree_dup.root != tree_odd.root


@pytest.mark.asyncio
async def test_s3_secret_decrypt_and_backup_restore_vault_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """H-1 & M-6 / recovery: S3ArchivalEngine decrypts ciphertext; backup/restore preserves KeyVault."""
    plain_secret = secrets.token_urlsafe(24)
    enc = encrypt_value(plain_secret, get_device_key())
    assert S3ArchivalEngine.resolve_secret_access_key(enc) == plain_secret

    # Backup & restore roundtrip preserves secrets/key_vault files
    data_dir = tmp_path / "sentinel-data"
    (data_dir / "analytics").mkdir(parents=True)
    vault_sub = data_dir / "secrets" / "key_vault"
    vault_sub.mkdir(parents=True)
    db_file = data_dir / "analytics" / "sentinel.db"
    import sqlite3

    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)")
    conn.close()
    v_test = KeyVault(vault_sub)
    ep = v_test.rotate_epoch()

    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(tmp_path / "nonexistent.yaml"))
    backup_path_str = create_backup(str(data_dir))
    assert backup_path_str is not None

    # Wipe key_vault, then restore and confirm epoch file restored
    shutil.rmtree(vault_sub)
    restore_backup(backup_path_str, str(data_dir))
    restored_vault = KeyVault(vault_sub)
    assert any(e.epoch_id == ep.epoch_id for e in restored_vault.list_epochs())


@pytest.mark.asyncio
async def test_migration_016_idempotency(tmp_path: Path) -> None:
    """F-10: Running run_migrations twice applies cleanly and returns [] on second pass."""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'mig16.db').as_posix()}"
    eng = get_engine(db_url)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        first = await run_migrations(eng)
        assert "016" in first
        second = await run_migrations(eng)
        assert second == []
    finally:
        await eng.dispose()
