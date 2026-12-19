"""Comprehensive regression tests for Phoenix Drill #1 backend core & runtime fixes."""

from __future__ import annotations

import ast
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import secrets
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import numpy as np
from pydantic import ValidationError
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.alert_worker import (
    ClipFinalizedEvent,
    finalize_clip,
    persist_alert,
)
from sentinel.config import SentinelConfig, load_config
from sentinel.faces import crypto as face_crypto
from sentinel.faces.persist import FaceEventPersister
from sentinel.footage.actions import _purge_cameras
from sentinel.footage.wipe import wipe_tenant_footage
from sentinel.gpu_runtime.nvml_governor import reset_nvml_cache
from sentinel.gpu_runtime.voi_scheduler import (
    VoiBanditIntegrityError,
    VoiBanditSession,
    VoIScheduler,
)
from sentinel.gpu_runtime.vram_ledger import (
    SLOT_PLUGIN_SANDBOX,
    SLOT_RISK_FORENSIC_ORT,
    VRAMLedger,
)
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.base import get_engine
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.cellular import DeferredClipRequest
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSubjectRequest,
    KnownFace,
    Site,
)
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.motion_proposal import MotionProposalConfig
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternEvent,
    PatternEventClip,
    PatternFeedback,
    PatternSiteSettings,
)
from sentinel.models.s3_archive import ArchivedClipMetadata
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.notifications.email import send_email_alert
from sentinel.notifications.slack import send_slack_alert
from sentinel.patterns import catalog
from sentinel.patterns.calibration import camera_statistics, invalidate_stale_calibrations
from sentinel.patterns.messages import (
    PURPOSE as PATTERN_PURPOSE,
    TYPE_CLIP,
    TYPE_EVENT,
    PatternClipPayload,
    PatternEventPayload,
)
from sentinel.patterns.persist import PatternEventPersister
from sentinel.patterns.policy import load_pattern_settings
from sentinel.patterns.pose import build_job
from sentinel.patterns.stage import PatternStage
from sentinel.patterns.storage import dpia_root
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import PluginRegistry, PluginSandboxError
from sentinel.provenance.key_vault import (
    KeyVault,
    KeyVaultError,
    default_key_vault_dir,
)
from sentinel.provenance.models import ProvenanceReceipt
from sentinel.provenance.quorum_sig import verify_provenance_receipt
from sentinel.remote import HeartbeatClient
from sentinel.security.hardware_rot import EvidenceSigner, HardwareRootOfTrust
from sentinel.security.merkle_audit import MerkleAuditEngine
from sentinel.services.live_relay import CameraChannel, LiveViewer, _sanitize_pt
from sentinel.utils.envelope import build_envelope, clear_device_key_cache
from sentinel.utils.logging import setup_logging
from sentinel.utils.network import UnsafeURL, validate_rtsp_url
from tests.conftest import _setup_db


def _dyn_secret() -> str:
    return secrets.token_urlsafe(24)


# ---------------------------------------------------------------------------
# 1. GOP Clip Finalization, Provenance Receipt Sealing & Alert Race Idempotency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gop_clip_finalization_seals_provenance_receipt_and_forbids_unknown_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_dir = tmp_path / "vault"
    host_mid = tmp_path / "host-machine-id"
    host_mid.write_text(secrets.token_hex(16), encoding="utf-8")
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(vault_dir))
    monkeypatch.setenv("SENTINEL_HOST_MACHINE_ID_FILE", str(host_mid))
    test_rot = HardwareRootOfTrust(key_dir=vault_dir)
    monkeypatch.setattr("sentinel.provenance.quorum_sig.global_hardware_rot", test_rot)

    with pytest.raises(ValidationError):
        ClipFinalizedEvent.model_validate(
            {
                "event_kind": "clip_finalized",
                "source_event_id": "src_" + secrets.token_hex(12),
                "tenant_id": 1,
                "camera_id": 1,
                "clip_path": "/tmp/c.mp4",
                "duration_s": 5.0,
                "size_bytes": 100,
                "provenance": {
                    "gop_merkle_root": "a" * 64,
                    "sei_chain_head": "b" * 64,
                    "unexpected_extra": True,
                },
            }
        )

    engine = await _setup_db()
    try:
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        sf = async_sessionmaker(engine, expire_on_commit=False)
        async with sf() as session:
            tenant = Tenant(name="Alpha", slug="alpha-" + secrets.token_hex(4))
            session.add(tenant)
            await session.flush()
            cam = Camera(
                tenant_id=tenant.id,
                name="Gate",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.50:554/live",
                is_enabled=True,
            )
            session.add(cam)
            await session.flush()
            tid, cid = tenant.id, cam.id
            await session.commit()

        clip_dir = Path(config.storage.clips_dir) / str(tid) / str(cid)
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip_file = clip_dir / "gop_clip.mp4"
        clip_bytes = secrets.token_bytes(256)
        clip_file.write_bytes(clip_bytes)
        clip_sha = hashlib.sha256(clip_bytes).hexdigest()

        source_event_id = "evt_" + secrets.token_hex(12)
        alert_data = {
            "source_event_id": source_event_id,
            "tenant_id": tid,
            "camera_id": cid,
            "alert_type": "intrusion",
            "severity": "high",
            "confidence": 0.91,
            "clip_path": str(clip_file),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        persisted = await persist_alert(engine, alert_data, source_event_id, config)
        assert persisted is not None
        alert_id, created = persisted
        assert created is True and alert_id > 0

        gop_root = hashlib.sha256(b"gop-root").hexdigest()
        sei_head = hashlib.sha256(b"sei-head").hexdigest()
        model_sha = hashlib.sha256(b"yolov8s.onnx").hexdigest()
        trt_hmac = hashlib.sha256(b"yolov8s.engine.hmac").hexdigest()
        finalized_payload = {
            "event_kind": "clip_finalized",
            "source_event_id": source_event_id,
            "tenant_id": tid,
            "camera_id": cid,
            "clip_path": str(clip_file),
            "duration_s": 8.5,
            "size_bytes": len(clip_bytes),
            "sha256": clip_sha,
            "provenance": {
                "remux_mode": "lossless_mp4_remux",
                "gop_count": 4,
                "gop_merkle_root": gop_root,
                "sei_chain_head": sei_head,
                "epoch_id": 0,
                "gop_forensic_score": 0.99,
                "model_sha256": model_sha,
                "trt_hmac": trt_hmac,
            },
        }
        ok = await finalize_clip(engine, finalized_payload, config)
        assert ok is True
        assert (clip_file.stat().st_mode & 0o777) == 0o440

        async with sf() as session:
            clip_row = (
                await session.execute(
                    select(AlertClip).where(AlertClip.alert_id == alert_id)
                )
            ).scalar_one()
            assert clip_row.recording_status == "ready"
            assert clip_row.sha256 == clip_sha

            receipt = (
                await session.execute(
                    select(ProvenanceReceipt).where(
                        ProvenanceReceipt.alert_id == alert_id
                    )
                )
            ).scalar_one()
            assert receipt.gop_merkle_root == gop_root
            assert receipt.sei_chain_head == sei_head
            ok_sig, reason_msg = verify_provenance_receipt(
                receipt,
                rot=test_rot,
                observed_clip_sha256=clip_sha,
            )
            assert ok_sig is True, reason_msg
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_persist_alert_integrity_error_race_returns_existing_idempotently(
    tmp_path: Path,
) -> None:
    engine = await _setup_db()
    try:
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        sf = async_sessionmaker(engine, expire_on_commit=False)
        src_id = "race_" + secrets.token_hex(12)
        async with sf() as session:
            t = Tenant(name="RaceTenant", slug="race-" + secrets.token_hex(4))
            session.add(t)
            await session.flush()
            c = Camera(
                tenant_id=t.id,
                name="Cam",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.51:554/live",
                is_enabled=True,
            )
            session.add(c)
            await session.flush()
            winner = Alert(
                source_event_id=src_id,
                tenant_id=t.id,
                camera_id=c.id,
                alert_type="intrusion",
                severity="high",
                confidence=0.88,
            )
            session.add(winner)
            await session.commit()
            tid, cid, winner_id = t.id, c.id, winner.id

        call_num = {"selects": 0}
        real_maker = async_sessionmaker(engine, expire_on_commit=False)

        class _RaceSessionProxy:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            async def __aenter__(self) -> "_RaceSessionProxy":
                await self._inner.__aenter__()
                return self

            async def __aexit__(self, *exc: Any) -> Any:
                return await self._inner.__aexit__(*exc)

            def add(self, obj: Any) -> None:
                self._inner.add(obj)

            async def flush(self) -> None:
                raise IntegrityError("INSERT INTO alerts ...", {}, Exception("UNIQUE"))

            async def rollback(self) -> None:
                await self._inner.rollback()

            async def execute(self, stmt: Any, *a: Any, **kw: Any) -> Any:
                sql = str(stmt)
                if "alerts.source_event_id" in sql:
                    call_num["selects"] += 1
                    if call_num["selects"] == 1:
                        res = MagicMock()
                        res.scalar_one_or_none.return_value = None
                        return res
                return await self._inner.execute(stmt, *a, **kw)

        with patch(
            "sentinel.alert_worker.async_sessionmaker",
            return_value=lambda: _RaceSessionProxy(real_maker()),
        ):
            persisted = await persist_alert(
                engine,
                {
                    "source_event_id": src_id,
                    "tenant_id": tid,
                    "camera_id": cid,
                    "alert_type": "intrusion",
                    "severity": "high",
                    "confidence": 0.88,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
                src_id,
                config,
            )
        assert persisted == (winner_id, False)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 2. KeyVault Multi-Container Host Binding, Disk Reload, Honest TPM & BYOK Reject
# ---------------------------------------------------------------------------


def test_key_vault_host_binding_disk_reload_honest_tpm_and_byok_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_root = tmp_path / "secrets"
    secret_root.mkdir()
    monkeypatch.delenv("SENTINEL_KEY_VAULT_DIR", raising=False)
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secret_root))
    assert default_key_vault_dir() == secret_root / "key_vault"

    # Production fail-closed when vault directory cannot be persisted.
    bad_file = tmp_path / "not_a_dir"
    bad_file.write_text("file", encoding="utf-8")
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
    with pytest.raises(KeyVaultError):
        KeyVault(key_dir=bad_file / "child")
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "test")

    # Multi-container shared host machine-id + automatic ledger reload across instances.
    shared_vault_dir = tmp_path / "shared_vault"
    host_mid = tmp_path / "host_machine_id"
    host_mid.write_text("host-appliance-" + secrets.token_hex(12), encoding="utf-8")
    monkeypatch.setenv("SENTINEL_HOST_MACHINE_ID_FILE", str(host_mid))

    with patch("socket.gethostname", return_value="container-api"):
        api_vault = KeyVault(key_dir=shared_vault_dir)
    with patch("socket.gethostname", return_value="container-worker"):
        worker_vault = KeyVault(key_dir=shared_vault_dir)

    assert worker_vault.public_key_fingerprint == api_vault.public_key_fingerprint
    assert api_vault.tpm_sealed_active is False
    assert api_vault.backend_type == "host_bound_software_ratchet"

    # Rotate in api container; worker container must reload ledger from disk automatically.
    new_rec = api_vault.rotate_epoch()
    payload = b"forensic-clip-manifest-" + secrets.token_bytes(16)
    sig_raw = api_vault.sign_bytes(payload)

    assert worker_vault.get_epoch_public_key_pem(new_rec.epoch_id) == new_rec.public_key_pem
    assert worker_vault.verify_bytes(payload, sig_raw, epoch_id=new_rec.epoch_id) is True
    assert worker_vault.verify_bytes(payload, sig_raw, fingerprint=new_rec.public_key_fingerprint) is True

    # Honest TPM status + BYOK forgery rejection (CRITICAL S2-2).
    rot = HardwareRootOfTrust(key_dir=shared_vault_dir)
    rot_status = rot.get_status()
    assert rot_status["tpm_sealed_active"] is False
    assert rot_status["key_type"] == "Forward-Secure Ratcheted RoT"

    signer = EvidenceSigner(rot)
    signed_manifest = signer.create_evidence_manifest(
        tenant_id=1, evidence_type="clip", payload_bytes=b"clip", metadata={"camera_id": 7}
    )
    ok_ev, reason_ev = signer.verify_evidence_manifest(signed_manifest, payload_bytes=b"clip")
    assert ok_ev is True, reason_ev

    # Attacker signs canonical manifest with an external Ed25519 key (BYOK attack).
    attacker_sk = Ed25519PrivateKey.generate()
    attacker_pem = (
        attacker_sk.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    attacker_fp = hashlib.sha256(attacker_pem.encode("utf-8")).hexdigest()
    forged_evidence = dict(signed_manifest["evidence"])
    forged_evidence["epoch_id"] = 999
    forged_evidence["public_key_fingerprint"] = attacker_fp
    canonical = json.dumps(forged_evidence, sort_keys=True).encode("utf-8")
    forged_sig = base64.b64encode(attacker_sk.sign(canonical)).decode("ascii")
    forged_package = {
        "version": "1.0",
        "evidence": forged_evidence,
        "signature": {
            "algorithm": "Ed25519",
            "epoch_id": 999,
            "signature_base64": forged_sig,
            "public_key_pem": attacker_pem,
        },
    }
    ok_forged, forged_reason = signer.verify_evidence_manifest(forged_package)
    assert ok_forged is False
    assert "not enrolled" in forged_reason.lower()


# ---------------------------------------------------------------------------
# 3. Merkle Epoch Seal Metadata Binding & Faces Crypto v2 Length-Prefixed AAD
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merkle_epoch_seal_binds_tenant_and_bounds_and_faces_crypto_v2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_dir = tmp_path / "merkle_vault"
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(vault_dir))
    secret_dir = tmp_path / "face_secrets"
    secret_dir.mkdir()
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secret_dir))
    face_crypto.clear_device_key_cache()
    clear_device_key_cache()

    engine = await _setup_db()
    try:
        sf = async_sessionmaker(engine, expire_on_commit=False)
        merkle = MerkleAuditEngine(rot=HardwareRootOfTrust(key_dir=vault_dir))
        async with sf() as session:
            t1 = Tenant(name="T1", slug="t1-" + secrets.token_hex(4))
            t2 = Tenant(name="T2", slug="t2-" + secrets.token_hex(4))
            session.add_all([t1, t2])
            await session.flush()
            for i in range(3):
                await merkle.append_block(
                    session,
                    tenant_id=t1.id,
                    action=f"evt.{i}",
                    payload={"idx": i},
                    commit=False,
                )
            seal = await merkle.seal_epoch(session, tenant_id=t1.id, start_seq=1, end_seq=3)
            assert seal is not None
            await session.commit()

            assert merkle.verify_epoch_seal(seal) is True
            orig_tid = seal.tenant_id
            seal.tenant_id = t2.id
            assert merkle.verify_epoch_seal(seal) is False
            seal.tenant_id = orig_tid
            seal.start_sequence += 1
            assert merkle.verify_epoch_seal(seal) is False
    finally:
        await engine.dispose()

    # Faces crypto v2 length-prefixed AAD + delimiter-collision resistance.
    purpose = sorted(face_crypto.PURPOSES)[0]
    raw_bytes = secrets.token_bytes(64)
    blob_v2 = face_crypto.encrypt(purpose, raw_bytes, ("a|7", 1, "2"))
    assert blob_v2.startswith(b"v2:")
    assert face_crypto.decrypt(purpose, blob_v2, ("a|7", 1, "2")) == raw_bytes
    with pytest.raises(face_crypto.FaceCryptoError):
        face_crypto.decrypt(purpose, blob_v2, ("a", "7|1", "2"))


# ---------------------------------------------------------------------------
# 4. Live Relay Shadow Audience Cache Isolation & Shadow Skeleton Stripping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_relay_shadow_role_cache_isolation_and_skeleton_stripping() -> None:
    pat_name = sorted(catalog.PATTERNS)[0]
    shadow_pt = {
        "sh": True,
        "inactive": [],
        "stage": "alert",
        "risk": 0.91,
        "groups": [{"b": [10, 20, 100, 200], "pattern": pat_name, "level": "high"}],
        "rk": {"er": 0.95, "cp": 0.99, "es": 0.12},
        "sk": [{"b": [10, 20, 100, 200], "k": [[10, 20, 9]] * 17}],
    }
    viewer_out = _sanitize_pt(shadow_pt, role="viewer")
    owner_out = _sanitize_pt(shadow_pt, role="owner")
    assert viewer_out == {"sk": [], "inactive": []}
    assert owner_out is not None
    assert owner_out["stage"] == "alert"
    assert len(owner_out["sk"]) == 1

    # Verify CameraChannel._dispatch_meta does NOT poison viewer cache after owner encode!
    channel = CameraChannel(hub=MagicMock(), camera_id=99, tenant_id=1)
    owner_v = LiveViewer(
        websocket=MagicMock(),
        user_id=1,
        tenant_id=1,
        camera_id=99,
        role="owner",
        mode="guard",
    )
    viewer_v = LiveViewer(
        websocket=MagicMock(),
        user_id=2,
        tenant_id=1,
        camera_id=99,
        role="viewer",
        mode="guard",
    )
    channel.viewers = {owner_v, viewer_v}

    raw_pkt = json.dumps(
        {
            "t": "p",
            "seq": 1,
            "ts": 123456.0,
            "w": 1280,
            "h": 720,
            "ms": 8.0,
            "fps": 15.0,
            "objs": [],
            "pt": shadow_pt,
        }
    ).encode("utf-8")
    await channel._dispatch_meta(raw_pkt)

    owner_msg = json.loads(owner_v.meta[0])
    viewer_msg = json.loads(viewer_v.meta[0])
    assert owner_msg["pt"]["stage"] == "alert"
    assert len(owner_msg["pt"]["sk"]) == 1
    assert "stage" not in viewer_msg["pt"]
    assert "risk" not in viewer_msg["pt"]
    assert "rk" not in viewer_msg["pt"]
    assert viewer_msg["pt"]["sk"] == []


# ---------------------------------------------------------------------------
# 5. Tenant Wipe & Camera Purge FK Cascade + Faces/DPIA Filesystem Wipe
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wipe_tenant_footage_and_purge_cameras_handle_all_dependent_fks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_dir = tmp_path / "wipe_vault"
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(vault_dir))

    config = SentinelConfig()
    config.storage.clips_dir = str(tmp_path / "storage" / "clips")
    config.storage.faces_dir = str(tmp_path / "storage" / "faces")
    config.redis.url = "redis://127.0.0.1:1/0"
    monkeypatch.setenv("SENTINEL_STORAGE__FACES_DIR", config.storage.faces_dir)

    engine = await _setup_db()
    try:
        sf = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        async with sf() as session:
            await session.execute(text("PRAGMA foreign_keys = ON"))
            t1 = Tenant(name="WipeMe", slug="wipe-" + secrets.token_hex(4))
            t2 = Tenant(name="KeepMe", slug="keep-" + secrets.token_hex(4))
            session.add_all([t1, t2])
            await session.flush()

            u1 = User(
                tenant_id=t1.id,
                email="owner@wipe.test",
                password_hash=_dyn_secret(),
                role="owner",
            )
            u2 = User(
                tenant_id=t2.id,
                email="owner@keep.test",
                password_hash=_dyn_secret(),
                role="owner",
            )
            session.add_all([u1, u2])
            await session.flush()

            site1 = Site(tenant_id=t1.id, name="HQ", country="US", region="TX")
            session.add(site1)
            await session.flush()

            cam1 = Camera(
                tenant_id=t1.id,
                site_id=site1.id,
                name="Lobby",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.60:554/live",
                is_enabled=True,
            )
            cam2_deleted = Camera(
                tenant_id=t2.id,
                name="OldCam",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.61:554/live",
                is_enabled=False,
                deleted_at=now,
            )
            session.add_all([cam1, cam2_deleted])
            await session.flush()

            fp1 = FloorPlan(
                tenant_id=t1.id,
                name="Floor1",
                image_url="/tmp/fp.png",
                width_meters=10.0,
                height_meters=10.0,
            )
            fp2 = FloorPlan(
                tenant_id=t2.id,
                name="Floor2",
                image_url="/tmp/fp2.png",
                width_meters=10.0,
                height_meters=10.0,
            )
            session.add_all([fp1, fp2])
            await session.flush()

            for tid_x, cam_x, fp_x, uid_x in (
                (t1.id, cam1.id, fp1.id, u1.id),
                (t2.id, cam2_deleted.id, fp2.id, u2.id),
            ):
                session.add(
                    CameraCalibration(
                        tenant_id=tid_x,
                        camera_id=cam_x,
                        floor_plan_id=fp_x,
                        homography_matrix_json="[[1,0,0],[0,1,0],[0,0,1]]",
                        points_mapping_json="[]",
                    )
                )
                session.add(
                    VirtualStreamConfig(
                        tenant_id=tid_x, camera_id=cam_x, scenario="retail"
                    )
                )
                session.add(
                    FaceRecognitionLog(
                        tenant_id=tid_x,
                        camera_id=cam_x,
                        confidence=0.0,
                        is_recognized=False,
                    )
                )
                session.add(
                    MotionProposalConfig(tenant_id=tid_x, camera_id=cam_x)
                )
                session.add(AcousticConfig(tenant_id=tid_x, camera_id=cam_x))
                session.add(
                    AcousticEventLog(
                        tenant_id=tid_x,
                        camera_id=cam_x,
                        anomaly_type="glass_break",
                        confidence=0.9,
                        decibel_level=85.0,
                    )
                )
                prof = CameraProfile(
                    camera_id=cam_x, name="Default", template="general", is_active=True
                )
                session.add(prof)
                await session.flush()
                zone = Zone(
                    camera_id=cam_x,
                    profile_id=prof.id,
                    name="Z1",
                    zone_type="restricted",
                    polygon=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
                )
                session.add(zone)
                await session.flush()
                al = Alert(
                    tenant_id=tid_x,
                    camera_id=cam_x,
                    zone_id=zone.id,
                    alert_type="intrusion",
                    severity="high",
                    confidence=0.9,
                )
                session.add(al)
                await session.flush()
                session.add(
                    AlertClip(
                        alert_id=al.id,
                        file_path=f"/tmp/c_{tid_x}.mp4",
                        duration_s=5.0,
                        size_bytes=128,
                    )
                )
                session.add(
                    AlertNotification(
                        alert_id=al.id, user_id=uid_x, channel="email"
                    )
                )
                session.add(
                    DeferredClipRequest(
                        tenant_id=tid_x,
                        alert_id=al.id,
                        camera_id=cam_x,
                        requested_by_user_id=uid_x,
                    )
                )
                session.add(
                    ArchivedClipMetadata(
                        tenant_id=tid_x,
                        clip_filename=f"c_{tid_x}.mp4",
                        s3_bucket="b",
                        s3_key=f"k/{tid_x}",
                        file_size_bytes=128,
                        sha256_hash="a" * 64,
                    )
                )
                pe = PatternEvent(
                    tenant_id=tid_x,
                    camera_id=cam_x,
                    source_msg_id=secrets.token_hex(16),
                    pattern="contact_impulse",
                    stage="alert",
                    severity="high",
                    score=0.85,
                    threshold=0.70,
                    calibrated=False,
                    shadow=False,
                    delayed=False,
                    group_size=2,
                    effective_fps=10.0,
                    model=catalog.MODEL_ID,
                    scorer_version=catalog.SCORER_VERSION,
                    capture_ts=now.timestamp(),
                )
                session.add(pe)
                await session.flush()
                session.add(
                    PatternEventClip(
                        tenant_id=tid_x,
                        event_id=pe.id,
                        path=f"/tmp/pe_{tid_x}.mp4",
                        sha256="b" * 64,
                    )
                )
                session.add(
                    PatternFeedback(
                        tenant_id=tid_x,
                        event_id=pe.id,
                        label="true_resolved",
                        reviewer_role="owner",
                        user_id=uid_x,
                    )
                )

            rel = FaceRelease(
                tenant_id=t1.id,
                signer_name="Alice",
                signed_at=now,
                term_end=now + timedelta(days=365),
                release_doc_sha256="c" * 64,
                release_doc_path="/tmp/rel.pdf",
            )
            session.add(rel)
            await session.flush()
            session.add(
                KnownFace(
                    tenant_id=t1.id,
                    name="Alice",
                    label="staff",
                    embedding=b"v2:fake",
                    release_id=rel.id,
                )
            )
            session.add(
                KnownFace(
                    tenant_id=t2.id,
                    name="Visitor 41",
                    label="visitor",
                    embedding=b"v2:fake2",
                )
            )
            session.add(
                FaceSubjectRequest(
                    tenant_id=t1.id,
                    reference="REQ-" + secrets.token_hex(4),
                    kind="erasure",
                    subject_ref="Alice",
                    due_at=now + timedelta(days=30),
                )
            )
            session.add(FaceSettings(tenant_id=t1.id))
            await session.commit()
            t1_id, t2_id, u2_id, cam2_id = t1.id, t2.id, u2.id, cam2_deleted.id

        # Check bounded _next_visitor_number on t2.
        persister_faces = FaceEventPersister(
            faces_dir=config.storage.faces_dir, faces_enabled=True
        )
        async with sf() as session:
            assert await persister_faces._next_visitor_number(session, t2_id) == 42

        # Create media directories including faces_dir/<t1> and dpia_root()/<t1>.
        for root_dir in (
            Path(config.storage.clips_dir) / str(t1_id),
            Path(config.storage.faces_dir) / str(t1_id),
            dpia_root() / str(t1_id),
        ):
            root_dir.mkdir(parents=True, exist_ok=True)
            (root_dir / "artifact.bin").write_bytes(b"sensitive")

        keep_faces = Path(config.storage.faces_dir) / str(t2_id)
        keep_faces.mkdir(parents=True, exist_ok=True)
        (keep_faces / "keep.bin").write_bytes(b"keep")

        # Execute full wipe on t1 with foreign keys strictly enforced.
        async with sf() as session:
            await session.execute(text("PRAGMA foreign_keys = ON"))
            summary = await wipe_tenant_footage(session, t1_id, config)
            assert summary["alerts_deleted"] == 1
            assert summary["cameras_deleted"] == 1
            assert summary["kek_shredded"] is True

        assert not (Path(config.storage.clips_dir) / str(t1_id)).exists()
        assert not (Path(config.storage.faces_dir) / str(t1_id)).exists()
        assert not (dpia_root() / str(t1_id)).exists()
        assert (keep_faces / "keep.bin").is_file()

        # Execute _purge_cameras on t2's soft-deleted camera with dependent FK rows.
        async with sf() as session:
            await session.execute(text("PRAGMA foreign_keys = ON"))
            req = FootageChangeRequest(
                tenant_id=t2_id,
                action="camera.purge_deleted",
                params={},
                status="approved",
                requested_by=u2_id,
                required_approvals=1,
                created_at=now,
                expires_at=now + timedelta(hours=24),
            )
            session.add(req)
            await session.flush()
            purge_res = await _purge_cameras(session, req, config)
            await session.commit()
            assert purge_res["purged"] == 1
            assert purge_res["media_cleanup_total"] == 0
            assert purge_res["media_removed"] is True

            assert await session.get(Camera, cam2_id) is None
            preserved_alert = (
                await session.execute(select(Alert).where(Alert.tenant_id == t2_id))
            ).scalar_one()
            assert preserved_alert.camera_id is None
            assert preserved_alert.zone_id is None
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 6. PatternStage Migration 014 Persistence, Calibration Risk Loading & Stats
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pattern_stage_risk_calibration_persistence_gpu_bus_and_stats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_dir = tmp_path / "pat_secrets"
    secret_dir.mkdir()
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secret_dir))
    clear_device_key_cache()

    # Zero-copy GPU bus PoseJob skips CPU cv2.warpAffine crop_input (empty inputs array).
    dummy_frame = np.zeros((360, 640, 3), dtype=np.uint8)
    job_gpu = build_job(
        camera_id=1,
        seq=1,
        capture_ts=10.0,
        frame_bgr=dummy_frame,
        items=[(5, (40, 40, 200, 320))],
        use_gpu_bus=True,
    )
    assert job_gpu is not None
    assert job_gpu.inputs.shape[0] == 0

    engine = await _setup_db()
    try:
        sf = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        async with sf() as session:
            t1 = Tenant(name="Pat1", slug="pat1-" + secrets.token_hex(4))
            t2 = Tenant(name="Pat2", slug="pat2-" + secrets.token_hex(4))
            session.add_all([t1, t2])
            await session.flush()

            u1 = User(
                tenant_id=t1.id,
                email="pat1@example.com",
                password_hash=_dyn_secret(),
                role="owner",
            )
            u2 = User(
                tenant_id=t2.id,
                email="pat2@example.com",
                password_hash=_dyn_secret(),
                role="owner",
            )
            session.add_all([u1, u2])
            await session.flush()

            s1 = Site(
                tenant_id=t1.id,
                name="Site1",
                country="US",
                region="TX",
                site_type="retail",
            )
            s2 = Site(
                tenant_id=t2.id,
                name="Site2",
                country="US",
                region="TX",
                site_type="retail",
            )
            session.add_all([s1, s2])
            await session.flush()

            session.add(
                PatternSiteSettings(
                    site_id=s1.id,
                    tenant_id=t1.id,
                    sampling_opt_in=True,
                )
            )
            cam1 = Camera(
                tenant_id=t1.id,
                site_id=s1.id,
                name="Cam1",
                source_type="rtsp",
                source_uri="rtsp://192.168.1.70:554/live",
                audience="public_facing",
                is_enabled=True,
            )
            session.add(cam1)
            await session.flush()
            session.add(
                CameraProfile(
                    camera_id=cam1.id,
                    name="Default",
                    template="general",
                    is_active=True,
                    created_at=now - timedelta(hours=36),
                )
            )

            session.add(
                PatternCameraSettings(
                    camera_id=cam1.id,
                    tenant_id=t1.id,
                    enabled=True,
                    shadow=False,
                    patterns_json={"contact_impulse": True},
                )
            )
            feat_name = sorted(catalog.PATTERNS["contact_impulse"].priors)[0]
            cal1 = PatternCalibration(
                tenant_id=t1.id,
                site_id=s1.id,
                pattern="contact_impulse",
                kind="platt",
                bias=-0.2,
                scale=1.1,
                n_events=50,
                n_pos=25,
                n_neg=25,
                model=catalog.MODEL_ID,
                scorer_version=catalog.SCORER_VERSION,
                status="active",
                proposed_by=u1.id,
                hessian_diag_json={feat_name: 4.0, "_bias": 2.0},
                conformal_q_json={"q_hat": 0.42, "alpha": 0.05},
                eprocess_cfg_json={"alpha": 0.01, "lambda_grid": [0.5, 1.0]},
            )
            stale1 = PatternCalibration(
                tenant_id=t1.id,
                site_id=s1.id,
                pattern="rapid_approach",
                kind="platt",
                bias=0.0,
                scale=1.0,
                n_events=30,
                n_pos=15,
                n_neg=15,
                model=catalog.MODEL_ID,
                scorer_version="0.0.1-old",
                status="active",
                proposed_by=u1.id,
            )
            stale2 = PatternCalibration(
                tenant_id=t2.id,
                site_id=s2.id,
                pattern="rapid_approach",
                kind="platt",
                bias=0.0,
                scale=1.0,
                n_events=30,
                n_pos=15,
                n_neg=15,
                model=catalog.MODEL_ID,
                scorer_version="0.0.1-old",
                status="active",
                proposed_by=u2.id,
            )
            session.add_all([cal1, stale1, stale2])
            await session.commit()
            t1_id, t2_id, cam1_id, u1_id = t1.id, t2.id, cam1.id, u1.id

        # Policy loads Migration 014 risk calibration JSON fields.
        async with sf() as session:
            eff_map = await load_pattern_settings(
                session, patterns_enabled=True, camera_ids={cam1_id}
            )
            eff = eff_map[cam1_id]
            assert eff.enabled is True
            cal_params = eff.calibration["contact_impulse"]
            assert cal_params.hessian_diag == {feat_name: 4.0, "_bias": 2.0}
            assert cal_params.conformal_q == {"q_hat": 0.42, "alpha": 0.05}
            assert cal_params.eprocess_cfg == {"alpha": 0.01, "lambda_grid": [0.5, 1.0]}

            # Tenant-scoped invalidate_stale_calibrations only touches t1.
            invalidated = await invalidate_stale_calibrations(session, tenant_id=t1_id)
            await session.commit()
            assert invalidated == 1
            remaining_t2 = (
                await session.execute(
                    select(func.count())
                    .select_from(PatternCalibration)
                    .where(
                        PatternCalibration.tenant_id == t2_id,
                        PatternCalibration.status == "active",
                    )
                )
            ).scalar_one()
            assert remaining_t2 == 1

        # Verify PatternStage wires risk calibration from EffectivePatternSettings.
        stage = PatternStage(config=SentinelConfig().patterns, enabled=True)
        stage.set_settings(cam1_id, eff)
        assert "contact_impulse" in stage._cams[cam1_id].events.risk_metadata

        # Verify PatternEventPersister persists Migration 014 columns + locks clip 0o440.
        p_clip_dir = tmp_path / "pclips" / str(t1_id) / str(cam1_id)
        p_clip_dir.mkdir(parents=True, exist_ok=True)
        p_clip = p_clip_dir / "impulse.mp4"
        p_clip_bytes = b"pattern-clip-bytes"
        p_clip.write_bytes(p_clip_bytes)
        p_clip_sha = hashlib.sha256(p_clip_bytes).hexdigest()

        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "pclips")
        persister = PatternEventPersister(config, notifications_enabled=False)

        event_msg_id = secrets.token_hex(16)
        payload = PatternEventPayload(
            msg_id=event_msg_id,
            camera_id=cam1_id,
            pattern="contact_impulse",
            stage="alert",
            score=0.91,
            threshold=0.50,
            calibrated=True,
            shadow=False,
            signals=[],
            features={feat_name: 0.93},
            group_size=2,
            effective_fps=12.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=now.timestamp(),
            seq=10,
            dedupe_cell=5,
            e_value=125.5,
            conformal_p=0.985,
            epistemic_sd=0.042,
            window_features=[{feat_name: 0.8}] * 8,
        )
        env_fields = build_envelope(
            PATTERN_PURPOSE,
            TYPE_EVENT,
            cam1_id,
            payload.model_dump(mode="json"),
            msg_id=event_msg_id,
            ts=now.timestamp(),
        )
        clip_msg_id = secrets.token_hex(16)
        clip_payload = PatternClipPayload(
            msg_id=clip_msg_id,
            event_msg_id=event_msg_id,
            camera_id=cam1_id,
            path=str(p_clip),
            sha256=p_clip_sha,
            duration_s=6.0,
        )
        clip_fields = build_envelope(
            PATTERN_PURPOSE,
            TYPE_CLIP,
            cam1_id,
            clip_payload.model_dump(mode="json"),
            msg_id=clip_msg_id,
            ts=now.timestamp(),
        )

        async with sf() as session:
            res_evt = await persister.persist_event(session, persister.open(env_fields))
            assert res_evt.status == "persisted" and res_evt.event_id is not None
            res_clip = await persister.persist_clip(session, persister.open(clip_fields))
            assert res_clip.status == "persisted"
            await session.commit()
            event_id = res_evt.event_id

        assert (p_clip.stat().st_mode & 0o777) == 0o440

        async with sf() as session:
            pe_row = await session.get(PatternEvent, event_id)
            assert pe_row is not None
            assert pe_row.e_value == pytest.approx(125.5)
            assert pe_row.conformal_p == pytest.approx(0.985)
            assert pe_row.epistemic_sd == pytest.approx(0.042)

            session.add(
                PatternFeedback(
                    tenant_id=t1_id,
                    event_id=event_id,
                    label="false_benign",
                    reviewer_role="owner",
                    user_id=u1_id,
                )
            )
            await session.commit()

            stats = await camera_statistics(session, t1_id, now=now)
            cam_stats = stats[cam1_id]
            assert cam_stats["alert_events_7d"] == 1
            assert cam_stats["n_labeled"] == 1
            # Camera created 36h ago (= 1.5 days), 1 false positive -> ~0.667/day (not 1/7 = 0.143/day!).
            assert cam_stats["false_alerts_per_camera_day"] == pytest.approx(
                1.0 / 1.5, rel=0.05
            )
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 7. Biometric Air-Gap, VoI SHA-256, Plugin Sandbox, Migration 015 & Hardening
# ---------------------------------------------------------------------------


def test_zero_faces_imports_in_gpu_runtime_and_patterns() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    for subdir in ("sentinel/gpu_runtime", "sentinel/patterns"):
        for py_file in sorted((repo_root / subdir).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not (
                            alias.name == "sentinel.faces"
                            or alias.name.startswith("sentinel.faces.")
                        ), f"Forbidden biometric import {alias.name} in {py_file}"
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    assert not (
                        mod == "sentinel.faces" or mod.startswith("sentinel.faces.")
                    ), f"Forbidden biometric from-import {mod} in {py_file}"
                    if mod == "sentinel":
                        assert all(
                            alias.name != "faces" for alias in node.names
                        ), f"Forbidden 'from sentinel import faces' in {py_file}"


def test_voi_bandit_sha256_verification_vram_ledger_and_tenant_trajectories(
    tmp_path: Path,
) -> None:
    onnx_file = tmp_path / "voi_bandit.onnx"
    onnx_bytes = b"dummy-onnx-model-bytes"
    onnx_file.write_bytes(onnx_bytes)

    class _FakeSession:
        def get_providers(self) -> list[str]:
            return ["CUDAExecutionProvider"]

        def get_inputs(self) -> list[Any]:
            inp = MagicMock()
            inp.name = "x"
            inp.type = "tensor(float32)"
            inp.shape = [32, 4]
            return [inp]

        def get_outputs(self) -> list[Any]:
            out = MagicMock()
            out.name = "y"
            return [out]

        def run(self, _out: Any, feeds: dict[str, Any]) -> list[np.ndarray]:
            batch = feeds["x"].shape[0]
            return [np.full((batch, 3), 0.5, dtype=np.float32)]

    # Missing .sha256 / .manifest.json sidecar must fail closed.
    with pytest.raises(VoiBanditIntegrityError):
        VoiBanditSession(onnx_file, session_factory=lambda _p: _FakeSession())

    # Wrong digest must fail closed.
    sidecar = tmp_path / "voi_bandit.onnx.sha256"
    sidecar.write_text("0" * 64 + "  voi_bandit.onnx\n", encoding="utf-8")
    with pytest.raises(VoiBanditIntegrityError):
        VoiBanditSession(onnx_file, session_factory=lambda _p: _FakeSession())

    # Matching digest succeeds and reserves VRAMLedger slot when passed.
    real_sha = hashlib.sha256(onnx_bytes).hexdigest()
    sidecar.write_text(f"{real_sha}  voi_bandit.onnx\n", encoding="utf-8")
    ledger = VRAMLedger()
    bandit = VoiBanditSession(
        onnx_file,
        session_factory=lambda _p: _FakeSession(),
        vram_ledger=ledger,
    )
    assert bandit.model_sha256 == real_sha
    assert ledger.slot(SLOT_RISK_FORENSIC_ORT).allocations.get("voi_bandit") == 16

    sched = VoIScheduler(bandit_session=bandit)
    sched.record_trajectory(
        kinematic_entropy=0.4,
        epistemic_sd=0.2,
        zone_risk=0.5,
        nvml_headroom=0.8,
        action_a=1,
        gpu_ms=2.2,
        alert_info_gain=0.3,
        tenant_id=10,
    )
    sched.record_trajectory(
        kinematic_entropy=0.8,
        epistemic_sd=0.5,
        zone_risk=0.7,
        nvml_headroom=0.6,
        action_a=2,
        gpu_ms=4.0,
        alert_info_gain=0.9,
        tenant_id=20,
    )
    assert len(sched.export_trajectories(tenant_id=10)) == 1
    assert sched.export_trajectories(tenant_id=10)[0]["tenant_id"] == 10
    reset_nvml_cache()


def test_plugin_registry_tenant_scoping_path_traversal_and_vram_release() -> None:
    from sentinel.plugins.base import VisionDetectorPlugin

    class _TenantStubDetector(VisionDetectorPlugin):
        def detect(self, frame, confidence_threshold: float = 0.4):
            cls_name = (self.manifest.output_classes or ["obj"])[0]
            return [{"bbox": [0, 0, 10, 10], "class_name": cls_name, "confidence": 0.9}]

    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    base_used = sum(ledger.slot(SLOT_PLUGIN_SANDBOX).allocations.values())

    m1 = PluginManifest(
        plugin_id="shared-slug",
        name="Tenant1 Plugin",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["t1_obj"],
        runtime_config={"vram_mb": 64},
    )
    m2 = PluginManifest(
        plugin_id="shared-slug",
        name="Tenant2 Plugin",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["t2_obj"],
        runtime_config={"vram_mb": 96},
    )
    registry.register_manifest(m1, plugin_instance=_TenantStubDetector(m1), tenant_id=1)
    registry.register_manifest(m2, plugin_instance=_TenantStubDetector(m2), tenant_id=2)
    assert (
        sum(ledger.slot(SLOT_PLUGIN_SANDBOX).allocations.values())
        == base_used + 64 + 96
    )

    det1 = registry.execute_detector("shared-slug", None, tenant_id=1)
    det2 = registry.execute_detector("shared-slug", None, tenant_id=2)
    assert det1[0]["class_name"] == "t1_obj"
    assert det2[0]["class_name"] == "t2_obj"
    with pytest.raises(KeyError):
        registry.execute_detector("shared-slug", None, tenant_id=3)

    assert registry.unregister_plugin("shared-slug", tenant_id=1) is True
    assert (
        sum(ledger.slot(SLOT_PLUGIN_SANDBOX).allocations.values())
        == base_used + 96
    )
    assert registry.unregister_plugin("shared-slug", tenant_id=2) is True
    assert sum(ledger.slot(SLOT_PLUGIN_SANDBOX).allocations.values()) == base_used

    # Path traversal and arbitrary host file entrypoints are rejected.
    for bad_ep in ("../../sentinel/config.py:load", "/etc/passwd:main", "os.path:join"):
        bad_manifest = PluginManifest(
            plugin_id="bad-ep",
            name="Bad",
            version="1.0.0",
            plugin_type=PluginType.VISION_DETECTOR,
            entrypoint=bad_ep,
        )
        with pytest.raises(PluginSandboxError):
            registry.register_manifest(bad_manifest, tenant_id=1)


@pytest.mark.asyncio
async def test_migration_015_config_alias_heartbeat_loop_logging_and_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Migration 015 creates provenance tables + composite indexes cleanly from version 014.
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'mig015.db').as_posix()}"
    eng = get_engine(db_url)
    try:
        async with eng.begin() as conn:
            await conn.exec_driver_sql(
                """
                CREATE TABLE schema_migrations (
                    version VARCHAR(20) PRIMARY KEY,
                    applied_at DATETIME NOT NULL
                )
                """
            )
            for ver in (
                "002",
                "003",
                "004",
                "005",
                "006",
                "007",
                "008",
                "009",
                "010",
                "011",
                "012",
                "013",
                "014",
            ):
                await conn.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (:v, '2026-01-01T00:00:00+00:00')"
                    ),
                    {"v": ver},
                )
        applied = await run_migrations(eng)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("015"):])
        async with eng.connect() as conn:
            tables = {
                row[0]
                for row in (
                    await conn.execute(
                        text("SELECT name FROM sqlite_master WHERE type='table'")
                    )
                ).all()
            }
            for expected_table in (
                "provenance_receipts",
                "owner_approval_keys",
                "detached_approval_signatures",
                "tenant_key_epochs",
                "ratchet_epoch_pubkeys",
            ):
                assert expected_table in tables

            indexes = {
                row[0]
                for row in (
                    await conn.execute(
                        text("SELECT name FROM sqlite_master WHERE type='index'")
                    )
                ).all()
            }
            assert "ix_face_recognition_log_tenant_face_created" in indexes
            assert "ix_face_recognition_log_tenant_camera_created" in indexes
            assert "ix_pattern_events_tenant_pattern_capture" in indexes
    finally:
        await eng.dispose()

    # SentinelConfig SENTINEL_ENV / SENTINEL_ENVIRONMENT="test" + legacy single-underscore sections.
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SENTINEL_ENV", "test")
    monkeypatch.setenv("SENTINEL_STREAMING_LIVE_MAX_FPS", "22")
    monkeypatch.setenv("SENTINEL_FACES_MAX_PEOPLE_PER_FRAME", "6")
    monkeypatch.setenv("SENTINEL_PATTERNS_MAX_BURST_CAMERAS", "3")
    cfg = load_config(tmp_path / "missing.yaml")
    assert cfg.environment == "test"
    assert cfg.streaming.live_max_fps == 22
    assert cfg.faces.max_people_per_frame == 6
    assert cfg.patterns.max_burst_cameras == 3

    # HeartbeatClient.start() inside a running asyncio event loop does not crash with RuntimeError.
    hb = HeartbeatClient(admin_url="https://telemetry.example.com", interval_s=60.0)
    with patch(
        "sentinel.remote.validate_public_webhook_destination",
        new=AsyncMock(return_value="https://telemetry.example.com"),
    ), patch.object(hb, "_send_heartbeat", return_value=True):
        hb.start()
        assert hb._running is True
        hb.stop()

    # RotatingFileHandler configured with 25 MiB x 5 backups.
    log_path = tmp_path / "logs" / "test_rot.log"
    logger_name = "sentinel.test.rot." + secrets.token_hex(4)
    rot_logger = setup_logging(logger_name, log_file=log_path)
    rot_handlers = [h for h in rot_logger.handlers if isinstance(h, RotatingFileHandler)]
    assert len(rot_handlers) == 1
    assert rot_handlers[0].maxBytes == 25 * 1024 * 1024
    assert rot_handlers[0].backupCount == 5
    for h in list(rot_logger.handlers):
        h.close()
        rot_logger.removeHandler(h)

    # SSRF blocking for internal Docker hosts, link-local metadata, and loopback DNS resolution.
    for unsafe_rtsp in (
        "rtsp://redis:6379/0",
        "rtsp://redis-transient:6380/0",
        "rtsp://faces:8001/stream",
        "rtsp://169.254.169.254/latest",
        "rtsp://127.0.0.1:8554/live",
    ):
        with pytest.raises(UnsafeURL):
            validate_rtsp_url(unsafe_rtsp)

    with patch(
        "socket.getaddrinfo",
        return_value=[(2, 1, 6, "", ("127.0.0.1", 554))],
    ):
        with pytest.raises(UnsafeURL):
            validate_rtsp_url("rtsp://rebind.attacker.example/live", resolve_dns=True)

    assert (
        await send_email_alert(
            to_email="sec@example.com",
            subject="Alert",
            body_text="Body",
            smtp_host="redis",
            smtp_port=6379,
            smtp_user="u",
            smtp_password=_dyn_secret(),
        )
        is False
    )

    # Slack webhook secret URL must never appear in error logs.
    secret_hook = "https://hooks.slack.com/services/T000/B000/" + _dyn_secret()
    with (
        patch(
            "sentinel.notifications.slack.validate_slack_webhook_destination",
            new=AsyncMock(return_value=secret_hook),
        ),
        patch("sentinel.notifications.slack.httpx.AsyncClient") as mock_http,
        caplog.at_level(logging.ERROR),
    ):
        mock_http.side_effect = RuntimeError(f"POST {secret_hook} timed out")
        ok = await send_slack_alert(webhook_url=secret_hook, text="Alert")
        assert ok is False
        assert secret_hook not in caplog.text
