"""Focused regression tests for Sweep-One + Sweep-Two fixes across data, footage, workers, notifications, storage, watchdog, and services."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import struct
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import zipfile

from cryptography.fernet import Fernet
import numpy as np
import pytest
from sqlalchemy import BigInteger, Text, select, text
from sqlalchemy.exc import IntegrityError

from sentinel.alert_engine import AlertEngine
from sentinel.alert_worker import (
    deliver_pending_notifications,
    finalize_clip,
    persist_alert,
    reconcile_pending_clips,
)
from sentinel.config import SentinelConfig
from sentinel.footage.actions import HANDLERS, _purge_cameras
from sentinel.footage.changes import (
    PRIVACY_COOLING_OFF,
    active_admin_ids,
    approve_change_request,
    create_change_request,
)
from sentinel.footage.coverage import COVERAGE_OPS
from sentinel.footage.executor import (
    EXECUTED_PENDING_FINALIZATION,
    reconcile_pending_finalizations_in_session,
)
from sentinel.footage.wipe import purge_tenant_redis, wipe_tenant_footage
from sentinel.maintenance import MaintenanceState, _enforce_one_tenant, _sqlite_path, run_due_maintenance
from sentinel.migrations.postconditions import repair_migration_backfills
from sentinel.migrations.runner import run_migrations
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit_chain import MerkleAuditBlock, MerkleEpochSeal
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.fleet import E2EEKeyEnvelope, FleetOTABundle
from sentinel.models.floor_plan import FloorPlan
from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.incident import Incident
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.outbox import CleanupOutboxItem, MigrationCheckpoint
from sentinel.models.pattern import PatternEvent, PatternEventClip
from sentinel.models.plate_read import VehicleOfInterest
from sentinel.models.plugin import InstalledPlugin
from sentinel.models.reid import CameraTopologyEdge
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.models.sensor import DigitalTwinAsset, RadarSensor, TamperEvent, ThermalConfig
from sentinel.models.sso import SSOIdentityLink, SSOProvider
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.notifications.dispatcher import NotificationDispatcher
from sentinel.notifications.email import send_email_alert
from sentinel.notifications.media import resolve_attachment
from sentinel.notifications.preferences import decrypt_preferences
from sentinel.notifications.slack import _build_slack_payload
from sentinel.notifications.sms import send_sms_alert
from sentinel.notifications.telegram import send_telegram_alert
from sentinel.notifications.whatsapp import send_whatsapp_alert
from sentinel.services.active_learning import ActiveLearningManager, FeedbackSubmission
from sentinel.services.cellular_mode import CellularModeManager
from sentinel.services.digest import format_digest_html
from sentinel.services.digital_twin import DigitalTwinService, HomographyCalibrator
from sentinel.services.ha_bridge import HomeAssistantBridgeManager, HomeAssistantDiscoveryBuilder
from sentinel.services.heatmap import flush_to_grid, record_detection
from sentinel.services.live_relay import LiveHub, LiveLimits, LiveViewer, sanitize_packet
from sentinel.services.nl_search import bytes_to_embedding
from sentinel.services.onvif_discovery import WSDiscoveryScanner, parse_probe_matches
from sentinel.services.reid import MAX_TRAJECTORY_LENGTH, CrossCameraTracker, ReIDFeatureExtractor
from sentinel.services.scheduler import _schedule_is_active
from sentinel.services.stream_simulator import VirtualStreamSimulator
from sentinel.services.timelapse import generate_timelapse
from sentinel.storage.circular_buffer import PreRollCircularBuffer, PreRollManager
from sentinel.storage.cleanup_outbox import (
    STATUS_DEAD_LETTER,
    STATUS_PENDING,
    _redact_error_message,
)
from sentinel.storage.compression import compress_clip
from sentinel.storage.false_positives import export_yolo_dataset, save_false_positive
from sentinel.storage.s3_archiver import S3ArchivalEngine, S3SigV4Signer
from sentinel.utils.security import encrypt_value
from sentinel.watchdog.health import get_system_health
from sentinel.watchdog.monitor import ProcessMonitor
from sentinel.watchdog.recovery import _folder_date, create_backup, restore_backup


# ── 1. Models & Migrations ────────────────────────────────────────────────────


def test_model_column_types_and_defaults():
    assert isinstance(AlertClip.__table__.c.size_bytes.type, BigInteger)
    assert isinstance(ArchivedClipMetadata.__table__.c.file_size_bytes.type, BigInteger)
    assert isinstance(FleetOTABundle.__table__.c.artifact_size_bytes.type, BigInteger)
    assert isinstance(S3ArchiveConfig.__table__.c.secret_access_key_enc.type, Text)
    assert isinstance(HABridgeConfig.__table__.c.mqtt_password_enc.type, Text)
    assert S3ArchiveConfig.__table__.c.access_key_id.default.arg == ""
    assert S3ArchiveConfig.__table__.c.secret_access_key_enc.default.arg == ""


@pytest.mark.asyncio
async def test_model_tenant_scoped_and_composite_unique_constraints():
    engine = get_engine("sqlite+aiosqlite:///")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t1 = Tenant(name="T1", slug="t1")
            t2 = Tenant(name="T2", slug="t2")
            session.add_all([t1, t2])
            await session.flush()
            t1_id, t2_id = t1.id, t2.id

            # Same plugin_id and node_id are allowed across different tenants.
            session.add_all([
                InstalledPlugin(tenant_id=t1_id, plugin_id="plug-a", name="A", version="1.0", plugin_type="alert_sink"),
                InstalledPlugin(tenant_id=t2_id, plugin_id="plug-a", name="A", version="1.0", plugin_type="alert_sink"),
                MeshNode(tenant_id=t1_id, node_id="node-1", hostname="h1", ip_address="10.0.0.1"),
                MeshNode(tenant_id=t2_id, node_id="node-1", hostname="h2", ip_address="10.0.0.2"),
            ])
            await session.commit()

            # Duplicate plugin_id within same tenant must fail.
            session.add(
                InstalledPlugin(tenant_id=t1_id, plugin_id="plug-a", name="Dup", version="1.0", plugin_type="alert_sink")
            )
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # Composite unique on MerkleEpochSeal(tenant_id, epoch_index)
            session.add_all([
                MerkleEpochSeal(
                    tenant_id=t1_id, epoch_index=1, start_sequence=1, end_sequence=10,
                    merkle_root="a" * 64, signature_base64="sig", public_key_fingerprint="f" * 64,
                ),
                MerkleEpochSeal(
                    tenant_id=t1_id, epoch_index=1, start_sequence=11, end_sequence=20,
                    merkle_root="b" * 64, signature_base64="sig", public_key_fingerprint="f" * 64,
                ),
            ])
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # VehicleOfInterest(tenant_id, plate_text)
            session.add_all([
                VehicleOfInterest(tenant_id=t1_id, plate_text="ABC123", label="v1"),
                VehicleOfInterest(tenant_id=t1_id, plate_text="ABC123", label="v2"),
            ])
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # SSOIdentityLink(provider_id, external_sub)
            u1 = User(tenant_id=t1_id, email="u1@t1.test", password_hash="x", role="viewer")
            p1 = SSOProvider(tenant_id=t1_id, provider_type="oidc", name="Okta")
            session.add_all([u1, p1])
            await session.flush()
            u1_id, p1_id = u1.id, p1.id
            session.add_all([
                SSOIdentityLink(tenant_id=t1_id, user_id=u1_id, provider_id=p1_id, external_sub="sub-1", email="u1@t1.test"),
                SSOIdentityLink(tenant_id=t1_id, user_id=u1_id, provider_id=p1_id, external_sub="sub-1", email="u1@t1.test"),
            ])
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # MeshStreamLease(camera_id) and CameraTopologyEdge(tenant_id, from_camera_id, to_camera_id)
            c1 = Camera(tenant_id=t1_id, name="C1", source_type="usb", source_uri="/dev/video0")
            c2 = Camera(tenant_id=t1_id, name="C2", source_type="usb", source_uri="/dev/video1")
            session.add_all([c1, c2])
            await session.flush()
            c1_id, c2_id = c1.id, c2.id
            session.add_all([
                MeshStreamLease(tenant_id=t1_id, camera_id=c1_id, assigned_node_id="n1", primary_node_id="n1"),
                MeshStreamLease(tenant_id=t1_id, camera_id=c1_id, assigned_node_id="n2", primary_node_id="n2"),
            ])
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            session.add_all([
                CameraTopologyEdge(tenant_id=t1_id, from_camera_id=c1_id, to_camera_id=c2_id),
                CameraTopologyEdge(tenant_id=t1_id, from_camera_id=c1_id, to_camera_id=c2_id),
            ])
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_031_replaces_legacy_global_unique_constraints(tmp_path):
    db_path = tmp_path / "mig031.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE installed_plugins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    plugin_id VARCHAR(64) NOT NULL UNIQUE,
                    name VARCHAR(100) NOT NULL,
                    version VARCHAR(32) NOT NULL,
                    plugin_type VARCHAR(32) NOT NULL,
                    description VARCHAR(255),
                    author VARCHAR(100),
                    entrypoint VARCHAR(255),
                    output_classes JSON,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    config_json JSON,
                    installed_at DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql(
                "INSERT INTO tenants(id, name, slug) VALUES (1, 'T1', 't1'), (2, 'T2', 't2')"
            )
            await conn.exec_driver_sql(
                "INSERT INTO installed_plugins(tenant_id, plugin_id, name, version, plugin_type, installed_at) "
                "VALUES (1, 'shared', 'P', '1.0', 'alert_sink', '2026-01-01T00:00:00Z')"
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-01-01')"),
                [{"v": f"{v:03d}"} for v in range(2, 31)],
            )

        applied = await run_migrations(engine)
        assert applied == ["031"]
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "INSERT INTO installed_plugins(tenant_id, plugin_id, name, version, plugin_type, is_active, installed_at) "
                "VALUES (2, 'shared', 'P', '1.0', 'alert_sink', 1, '2026-01-01T00:00:00Z')"
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_repair_migration_backfills_checks_decryptability_before_clearing(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'repair.db').as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            session.add(
                Camera(
                    tenant_id=t.id,
                    name="CorruptRTSP",
                    source_type="rtsp",
                    source_uri="enc:v1:not-a-valid-fernet-token",
                    source_fingerprint="f" * 64,
                )
            )
            session.add(
                MigrationCheckpoint(
                    migration_version="027",
                    task_name="camera_credentials_audit",
                    status="unresolved",
                    cursor_id=0,
                    total_rows=1,
                    processed_rows=0,
                    failed_rows=1,
                    details_json="{}",
                    last_error="corrupt",
                )
            )
            await session.commit()

        report = await repair_migration_backfills(engine, dry_run=False)
        assert report["migration_007"]["failed_camera_ids"]
        async for session in get_session(engine):
            cp = await session.scalar(
                select(MigrationCheckpoint).where(MigrationCheckpoint.migration_version == "027")
            )
            assert cp is not None and cp.status == "unresolved"
    finally:
        await engine.dispose()


# ── 2. Footage Dual-Control ───────────────────────────────────────────────────


def test_zone_create_registered_statically():
    assert "zone.create" in COVERAGE_OPS
    assert "zone.create" in HANDLERS


@pytest.mark.asyncio
async def test_purge_cameras_preserves_protected_pattern_events(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'purge.db').as_posix()}")
    cfg = SentinelConfig(storage={"clips_dir": str(tmp_path / "clips"), "faces_dir": str(tmp_path / "faces")})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            owner = User(tenant_id=t.id, email="o@t.test", password_hash="x", role="owner")
            cam = Camera(
                tenant_id=t.id, name="DelCam", source_type="usb", source_uri="/dev/video0",
                deleted_at=datetime.now(timezone.utc),
            )
            session.add_all([owner, cam])
            await session.flush()
            alert = Alert(
                tenant_id=t.id, camera_id=cam.id, alert_type="intrusion", severity="high",
                confidence=0.9, status="escalated", evidence_protected_at=datetime.now(timezone.utc),
            )
            session.add(alert)
            await session.flush()
            pe = PatternEvent(
                tenant_id=t.id, camera_id=cam.id, alert_id=alert.id,
                source_msg_id="msg-protected-1", pattern="loiter", stage="alert",
                severity="high", score=0.9, threshold=0.5, model="m", scorer_version="v1",
                capture_ts=1.0,
            )
            session.add(pe)
            await session.flush()
            clip_path = tmp_path / "clips" / str(t.id) / "protected.mp4"
            clip_path.parent.mkdir(parents=True, exist_ok=True)
            clip_path.write_bytes(b"evidence")
            session.add(PatternEventClip(tenant_id=t.id, event_id=pe.id, path=str(clip_path), sha256="a" * 64))
            req = FootageChangeRequest(
                tenant_id=t.id, action="camera.purge_deleted", params={}, status="executing",
                requested_by=owner.id, required_approvals=1,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            session.add(req)
            await session.commit()

            result = await _purge_cameras(session, req, cfg)
            assert result["purged"] == 0
            assert await session.get(PatternEvent, pe.id) is not None
            assert await session.scalar(select(PatternEventClip).where(PatternEventClip.event_id == pe.id)) is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_executor_no_head_of_line_starvation_for_pending_finalizations(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'hol.db').as_posix()}")
    cfg = SentinelConfig(storage={"clips_dir": str(tmp_path / "clips"), "faces_dir": str(tmp_path / "faces")})
    now = datetime.now(timezone.utc)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            owner = User(tenant_id=t.id, email="o@t.test", password_hash="x", role="owner")
            session.add(owner)
            await session.flush()
            blocked_req = FootageChangeRequest(
                tenant_id=t.id, action="recording.disable_clip_saving", params={},
                status=EXECUTED_PENDING_FINALIZATION, requested_by=owner.id, required_approvals=1,
                expires_at=now + timedelta(hours=1),
            )
            due_req = FootageChangeRequest(
                tenant_id=t.id, action="recording.disable_clip_saving", params={},
                status=EXECUTED_PENDING_FINALIZATION, requested_by=owner.id, required_approvals=1,
                expires_at=now + timedelta(hours=1),
            )
            session.add_all([blocked_req, due_req])
            await session.flush()
            session.add(
                CleanupOutboxItem(
                    tenant_id=t.id, action_request_id=blocked_req.id, media_kind="merkle_append",
                    target_ref=f"footage.change_executed:{blocked_req.id}",
                    payload_json=json.dumps({"action": "footage.change_executed", "payload": {}}),
                    status=STATUS_DEAD_LETTER, attempts=10, max_attempts=10,
                )
            )
            session.add(
                CleanupOutboxItem(
                    tenant_id=t.id, action_request_id=due_req.id, media_kind="merkle_append",
                    target_ref=f"footage.change_executed:{due_req.id}",
                    payload_json=json.dumps({
                        "action": "footage.change_executed",
                        "payload": {"change_request_id": due_req.id},
                    }),
                    status=STATUS_PENDING, attempts=0, max_attempts=10,
                )
            )
            await session.commit()

            summary = await reconcile_pending_finalizations_in_session(session, cfg, now=now, limit=1)
            assert summary["finalized"] == 1
            await session.refresh(due_req)
            await session.refresh(blocked_req)
            assert due_req.status == "executed"
            assert blocked_req.status == EXECUTED_PENDING_FINALIZATION
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_changes_exclude_platform_admin_and_duplicate_reconfirm_409(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'changes.db').as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            owner = User(tenant_id=t.id, email="o@t.test", password_hash="x", role="owner")
            plat_admin = User(
                tenant_id=t.id, email="pa@t.test", password_hash="x",
                role="admin", is_platform_admin=True, is_active=True,
            )
            tenant_admin = User(
                tenant_id=t.id, email="ta@t.test", password_hash="x",
                role="admin", is_platform_admin=False, is_active=True,
            )
            cam = Camera(tenant_id=t.id, name="C", source_type="usb", source_uri="/dev/video0")
            session.add_all([owner, plat_admin, tenant_admin, cam])
            await session.commit()

            admins = await active_admin_ids(session, t.id)
            assert admins == {tenant_admin.id}

            now = datetime.now(timezone.utc)
            req = await create_change_request(
                session, owner, "faces.camera.enable", {"camera_id": cam.id}, now=now
            )
            await session.commit()

            with pytest.raises(Exception) as exc_info:
                await approve_change_request(session, plat_admin, req.id, now=now)
            assert getattr(exc_info.value, "status_code", None) == 403

            # Simulate already-CONFIRMED row and ensure duplicate decision returns 409 not 500.
            approval = await session.scalar(
                select(FootageChangeApproval).where(
                    FootageChangeApproval.request_id == req.id,
                    FootageChangeApproval.user_id == owner.id,
                )
            )
            approval.decision = "confirmed"
            await session.commit()
            with pytest.raises(Exception) as exc_dup:
                await approve_change_request(
                    session, owner, req.id, now=now + PRIVACY_COOLING_OFF + timedelta(minutes=1)
                )
            assert getattr(exc_dup.value, "status_code", None) == 409
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_wipe_omits_redis_url_clears_disclosure_and_transient_keys(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wipe.db').as_posix()}")
    clips_dir = tmp_path / "clips"
    faces_dir = tmp_path / "faces"
    exports_dir = tmp_path / "exports"
    cfg = SentinelConfig(
        storage={
            "clips_dir": str(clips_dir),
            "faces_dir": str(faces_dir),
            "exports_dir": str(exports_dir),
        },
        redis={"url": "redis://secretuser:secretpass@127.0.0.1:6379/0"},
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            u = User(tenant_id=t.id, email="u@t.test", password_hash="x", role="owner")
            c = Camera(tenant_id=t.id, name="C", source_type="usb", source_uri="/dev/video0")
            inc = Incident(tenant_id=t.id, title="I", severity="high", alert_ids=[])
            session.add_all([u, c, inc])
            await session.flush()

            disc_file = exports_dir / f"tenant_{t.id}" / "disclosure" / "pack.zip"
            disc_file.parent.mkdir(parents=True, exist_ok=True)
            disc_file.write_bytes(b"secret-zip")

            session.add_all([
                DisclosurePack(
                    tenant_id=t.id, incident_id=inc.id, legal_basis="gdpr",
                    recipient_sha256="a" * 64, status="completed", redacted_archive_path=str(disc_file),
                ),
                DigitalTwinAsset(
                    tenant_id=t.id, media_type="image/png", sha256="b" * 64, payload=b"img", filename="f.png",
                ),
                E2EEKeyEnvelope(
                    tenant_id=t.id, user_id=u.id, key_kind="device_backup",
                    public_key_b64="pk", wrapped_envelope_json={},
                ),
                TamperEvent(tenant_id=t.id, camera_id=c.id, tamper_type="blind"),
                RadarSensor(tenant_id=t.id, name="R", endpoint_uri="tcp://10.0.0.1:1000"),
                ThermalConfig(tenant_id=t.id, camera_id=c.id),
            ])
            await session.commit()

            fake_redis = AsyncMock()

            async def _empty_scan(*_args, **_kwargs):
                if False:
                    yield

            fake_redis.scan_iter = _empty_scan
            fake_redis.xrange = AsyncMock(return_value=[])
            with patch("sentinel.footage.wipe._clear_transient_camera_keys", new_callable=AsyncMock) as mock_clear:
                await wipe_tenant_footage(session, t.id, cfg, redis_client=fake_redis)
                mock_clear.assert_awaited_once_with([c.id])

            assert not disc_file.exists()
            for model in (DisclosurePack, DigitalTwinAsset, E2EEKeyEnvelope, TamperEvent, RadarSensor, ThermalConfig):
                assert (await session.execute(select(model))).scalars().all() == []
            redis_item = await session.scalar(
                select(CleanupOutboxItem).where(CleanupOutboxItem.media_kind == "redis_tenant")
            )
            assert redis_item is not None
            assert "redis_url" not in (redis_item.payload_json or "")
            assert "secretpass" not in (redis_item.payload_json or "")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_purge_tenant_redis_clears_transient_keys_with_injected_client():
    fake_redis = AsyncMock()

    async def _empty_scan(*_args, **_kwargs):
        if False:
            yield

    fake_redis.scan_iter = _empty_scan
    fake_redis.xrange = AsyncMock(return_value=[])
    with patch("sentinel.footage.wipe._clear_transient_camera_keys", new_callable=AsyncMock) as mock_clear:
        await purge_tenant_redis("redis://localhost:6379/0", 1, [7, 8], redis_client=fake_redis)
        mock_clear.assert_awaited_once_with([7, 8])


# ── 3. Workers & Maintenance ──────────────────────────────────────────────────


def test_alert_engine_prunes_stale_cameras():
    t = 0.0
    engine = AlertEngine(flood_threshold=5, flood_window_s=10.0, clock=lambda: t)
    engine.record_alert(1)
    engine.record_alert(2)
    assert set(engine._alert_times.keys()) == {1, 2}
    t = 20.0
    engine.record_alert(3)
    assert set(engine._alert_times.keys()) == {3}


@pytest.mark.asyncio
async def test_alert_worker_dedup_inactive_bool_budget_naive_ts_and_zero_byte(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'worker.db').as_posix()}")
    clips_dir = tmp_path / "clips"
    cfg = SentinelConfig(storage={"clips_dir": str(clips_dir)})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            cam = Camera(tenant_id=t.id, name="C", source_type="usb", source_uri="/dev/video0")
            active_u = User(
                tenant_id=t.id, email="a@t.test", password_hash="x", role="owner", is_active=True,
                notification_prefs={"slack": {"enabled": True, "webhook_url": "https://hooks.slack.com/services/T/B/C", "hourly_budget": True}},
            )
            inactive_u = User(
                tenant_id=t.id, email="i@t.test", password_hash="x", role="viewer", is_active=False,
                notification_prefs={"slack": {"enabled": True, "webhook_url": "https://hooks.slack.com/services/T/B/C"}},
            )
            session.add_all([cam, active_u, inactive_u])
            await session.commit()
            tid, cid, uid_i = t.id, cam.id, inactive_u.id

        # Naive timestamp + bool hourly_budget (must not be treated as 1!)
        clip_path = clips_dir / str(tid) / str(cid) / "zero.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"")
        res = await persist_alert(
            engine,
            {
                "source_event_id": "evt-naive-00000001",
                "tenant_id": tid,
                "camera_id": cid,
                "alert_type": "intrusion",
                "severity": "high",
                "confidence": 0.9,
                "clip_path": str(clip_path),
                "timestamp": "2026-01-01T00:00:00",  # naive
            },
            config=cfg,
        )
        assert res is not None
        alert_id = res[0]

        # Add second ready clip (distinct path) to verify outerjoin duplication bug is fixed.
        clip_path_2 = clips_dir / str(tid) / str(cid) / "zero_2.mp4"
        clip_path_2.write_bytes(b"data")
        async for session in get_session(engine):
            clip1 = await session.scalar(select(AlertClip).where(AlertClip.alert_id == alert_id))
            clip1.recording_status = "ready"
            session.add(AlertClip(alert_id=alert_id, file_path=str(clip_path_2), duration_s=1.0, size_bytes=4, recording_status="ready"))
            session.add(AlertNotification(alert_id=alert_id, user_id=uid_i, channel="slack", delivery_status="pending"))
            await session.commit()

        with patch("sentinel.alert_worker.dispatch_with_tracking", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = {"delivery_status": "delivered", "last_error": None}
            delivered = await deliver_pending_notifications(engine, limit=10)
        assert delivered == 1
        assert mock_dispatch.await_count == 1
        assert mock_dispatch.await_args.kwargs["tenant_id"] == tid

        # finalize_clip must not overwrite already-ready clip.
        unchanged = await finalize_clip(
            engine,
            {
                "event_kind": "clip_finalized",
                "source_event_id": "evt-naive-00000001",
                "tenant_id": tid,
                "camera_id": cid,
                "clip_path": str(clip_path),
                "duration_s": 5.0,
                "size_bytes": 100,
                "error": "late failure",
            },
            cfg,
        )
        assert unchanged is True

        # reconcile_pending_clips marks stale 0-byte clip as failed.
        async for session in get_session(engine):
            stale_zero = AlertClip(
                alert_id=alert_id,
                file_path=str(clip_path),
                duration_s=1.0,
                size_bytes=0,
                recording_status="pending",
                created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
            session.add(stale_zero)
            await session.commit()
            zero_id = stale_zero.id

        updated = await reconcile_pending_clips(engine, config=cfg)
        assert updated == 1
        async for session in get_session(engine):
            reloaded = await session.get(AlertClip, zero_id)
            assert reloaded.recording_status == "failed"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_maintenance_sqlite_query_missing_protected_and_retry(tmp_path):
    assert _sqlite_path("sqlite+aiosqlite:////tmp/sentinel.db?mode=rwc") == Path("/tmp/sentinel.db")

    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'maint.db').as_posix()}")
    clips_dir = tmp_path / "clips"
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t = Tenant(name="T", slug="t")
            session.add(t)
            await session.flush()
            cam = Camera(tenant_id=t.id, name="C", source_type="usb", source_uri="/dev/video0")
            session.add(cam)
            await session.flush()
            alert = Alert(
                tenant_id=t.id, camera_id=cam.id, alert_type="weapon", severity="critical",
                confidence=0.95, status="escalated", evidence_protected_at=datetime.now(timezone.utc),
            )
            session.add(alert)
            await session.flush()
            missing_path = clips_dir / str(t.id) / "gone.mp4"
            clip = AlertClip(
                alert_id=alert.id, file_path=str(missing_path), duration_s=10.0, size_bytes=1234, recording_status="ready"
            )
            session.add(clip)
            await session.commit()

            await _enforce_one_tenant(session, clips_dir, t.id, 30)
            await session.refresh(clip)
            assert clip.recording_status == "missing_evidence"
            assert clip.size_bytes == 1234
            block = await session.scalar(select(MerkleAuditBlock).where(MerkleAuditBlock.action == "evidence.missing"))
            assert block is not None

        state = MaintenanceState(retention_at=-100000.0)
        before_mono = time.monotonic()
        with patch("sentinel.maintenance.enforce_tenant_retention", new_callable=AsyncMock, side_effect=RuntimeError("boom")):
            with patch("sentinel.maintenance.vacuum_if_pending", new_callable=AsyncMock):
                with patch("sentinel.maintenance.check_schedules", new_callable=AsyncMock):
                    with patch("sentinel.maintenance.flush_heatmaps", new_callable=AsyncMock):
                        with patch("sentinel.maintenance.run_due_footage_changes", new_callable=AsyncMock):
                            with patch("sentinel.maintenance._reconcile_cleanup_and_finalizations", new_callable=AsyncMock):
                                await run_due_maintenance(state, engine, SentinelConfig())
        # Failed retention must schedule a ~60s retry instead of jumping forward 24h.
        assert state.retention_at < before_mono - 86000.0
    finally:
        await engine.dispose()


# ── 4. Notifications ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_notification_sanitization_ssrf_and_tenant_scoping(tmp_path, caplog, monkeypatch):
    clips_dir = tmp_path / "clips"
    t1_file = clips_dir / "1" / "thumb.jpg"
    t2_file = clips_dir / "2" / "thumb.jpg"
    t1_file.parent.mkdir(parents=True, exist_ok=True)
    t2_file.parent.mkdir(parents=True, exist_ok=True)
    t1_file.write_bytes(b"\xff\xd8\xff\xe0jpg")
    t2_file.write_bytes(b"\xff\xd8\xff\xe0jpg")

    cfg = SentinelConfig(storage={"clips_dir": str(clips_dir)})
    monkeypatch.setattr("sentinel.notifications.media.load_config", lambda: cfg)

    assert resolve_attachment(str(t1_file), tenant_id=1, max_bytes=1024, suffixes={".jpg"}) == t1_file.resolve()
    assert resolve_attachment(str(t2_file), tenant_id=1, max_bytes=1024, suffixes={".jpg"}) is None

    # Telegram redacts raw exception containing bot token
    caplog.clear()
    with patch("telegram.Bot", side_effect=RuntimeError("https://api.telegram.org/botSECRET123/sendMessage")):
        ok = await send_telegram_alert("123", "x" * 5000, "SECRET123", tenant_id=1)
    assert ok is False
    assert "SECRET123" not in caplog.text

    # SMS / WhatsApp error sanitization + WhatsApp media_url validation
    assert await send_whatsapp_alert("+1", "hi", "sid", "tok", "+2", media_url="http://127.0.0.1/x.jpg") is False
    assert await send_sms_alert("+1", "hi", "sid", "tok", "+2") is False

    # Email rejects CRLF subject
    assert await send_email_alert(
        "to@example.com", "Bad\r\nBcc: evil@example.com", "body",
        "smtp.example.com", 587, "user", "pass", tenant_id=1,
    ) is False

    # Slack escapes mrkdwn control chars
    payload = _build_slack_payload("Hello <!channel> & <https://evil|x>", camera_name="Cam <1> & 2")
    assert "&lt;!channel&gt; &amp;" in payload["text"]
    assert "Cam &lt;1&gt; &amp; 2" in payload["attachments"][0]["blocks"][1]["elements"][0]["text"]

    # Dispatcher strips javascript: href and prunes _last_send
    d = NotificationDispatcher(sms_cooldown_s=1.0)
    html = d.format_html_email("intrusion", "high", "Cam", 0.9, clip_url="javascript:alert(1)")
    assert "javascript:" not in html
    d._last_send[(99, "sms", "old")] = -9999.0
    d.should_rate_limit(1, "sms", "new")
    assert (99, "sms", "old") not in d._last_send

    # Preferences decrypt supports previous rotated key
    old_key = Fernet.generate_key()
    new_key = Fernet.generate_key()
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    (secret_dir / "encryption.key").write_bytes(new_key)
    (secret_dir / "encryption.key.previous").write_bytes(old_key)
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secret_dir))
    prefs = decrypt_preferences({"telegram": {"enabled": True, "bot_token": encrypt_value("tok-old", old_key)}})
    assert prefs["telegram"]["bot_token"] == "tok-old"
    assert prefs["telegram"]["enabled"] is True


# ── 5. Storage ────────────────────────────────────────────────────────────────


def test_compression_s3_false_positives_and_circular_buffer_hardening(tmp_path, monkeypatch):
    clips_dir = tmp_path / "clips"
    t1_dir = clips_dir / "1"
    t1_dir.mkdir(parents=True)
    ro_clip = t1_dir / "sealed.mp4"
    ro_clip.write_bytes(b"video")
    os.chmod(ro_clip, 0o440)
    assert compress_clip(str(ro_clip), clips_dir=str(clips_dir), tenant_id=1) is None

    sym = t1_dir / "link.mp4"
    sym.symlink_to(ro_clip)
    assert compress_clip(str(sym), clips_dir=str(clips_dir), tenant_id=1) is None

    # S3 signer hardening
    signer = S3SigV4Signer("AKIA", "SECRET")
    with pytest.raises(ValueError, match="https://"):
        signer.generate_presigned_url("http://s3.amazonaws.com", "my-bucket", "a/b.mp4")
    with pytest.raises(ValueError, match="bucket"):
        signer.generate_presigned_url("https://s3.amazonaws.com", "BAD..BUCKET", "a/b.mp4")
    url = signer.generate_presigned_url("https://s3.amazonaws.com", "my-bucket", "a/my clip.mp4", expires_seconds=9999999)
    assert "X-Amz-Expires=604800" in url
    assert "my%20clip.mp4" in url

    prod_cfg = SimpleNamespace(environment="production")
    monkeypatch.setattr("sentinel.storage.s3_archiver.load_config", lambda: prod_cfg)
    with pytest.raises(RuntimeError, match="unencrypted"):
        S3ArchivalEngine.resolve_secret_access_key("plaintext-secret")

    # Cleanup outbox redacts Redis URLs
    assert "secretpass" not in _redact_error_message("failed connecting to redis://u:secretpass@host:6379/0")

    # False positives tenant scoping & positive alert_id validation
    with pytest.raises(ValueError):
        save_false_positive(True, 1, None, None, "person", 0.5, data_dir=str(tmp_path))
    fp1 = tmp_path / "false_positives" / "1" / "10"
    fp2 = tmp_path / "false_positives" / "2" / "20"
    fp1.mkdir(parents=True)
    fp2.mkdir(parents=True)
    (fp1 / "frame.jpg").write_bytes(b"img1")
    (fp2 / "frame.jpg").write_bytes(b"img2")
    out = export_yolo_dataset(data_dir=str(tmp_path), tenant_id=1)
    assert out["exported"] == 1

    # Circular buffer [-0:], oversized drop, remove_camera, LRU cap
    buf = PreRollCircularBuffer(camera_id=1, duration_seconds=1.0, fps=5.0, max_memory_bytes=10)
    assert buf.push(b"x" * 100) is None
    buf.push(b"abc", timestamp=1.0)
    assert buf.get_preroll(duration_seconds=0.0) == []

    mgr = PreRollManager(max_cameras=2)
    mgr.push_frame(1, b"a")
    mgr.push_frame(2, b"b")
    mgr.push_frame(3, b"c")
    assert mgr.extract_preroll(1) == []
    assert mgr.remove_camera(2) is True


# ── 6. Watchdog ───────────────────────────────────────────────────────────────


def test_watchdog_folder_date_atomic_backup_rollback_monitor_and_mount(tmp_path):
    root = tmp_path / "clips"
    nested = root / "2020-01-01" / "cam1" / "2026-08-01" / "clip.mp4"
    assert _folder_date(nested, root) == datetime(2026, 8, 1, tzinfo=timezone.utc)

    # Create backup stages atomically and restore rolls back on failure
    import sqlite3

    analytics = tmp_path / "analytics"
    analytics.mkdir()
    db_file = analytics / "sentinel.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO users VALUES (1, 'orig@test')")
    conn.execute("INSERT INTO schema_migrations VALUES ('031')")
    conn.commit()
    conn.close()

    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "encryption.key").write_text("orig-key", encoding="utf-8")

    bkp = create_backup(str(tmp_path))
    assert bkp is not None
    assert not any(p.name.startswith(".") for p in (tmp_path / "backups").iterdir())

    # Restore backup when os.replace fails on second item -> rolls back first item
    (secrets_dir / "encryption.key").write_text("live-key", encoding="utf-8")
    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk error mid-restore")
        return real_replace(src, dst)

    with patch("sentinel.watchdog.recovery.os.replace", side_effect=flaky_replace):
        with pytest.raises(OSError, match="disk error"):
            restore_backup(bkp, tmp_path)
    assert (secrets_dir / "encryption.key").read_text(encoding="utf-8") == "live-key"

    # Monitor non-blocking backoff and safe_mode recovery
    mon = ProcessMonitor(max_restarts=2, reset_window_s=60.0, backoff_delays=(30.0,))
    with patch.object(mon, "is_service_active", return_value=False), patch.object(mon, "restart_service", return_value=True):
        assert mon.check_and_restart("sentinel-api") == "restarted"
        assert mon.check_and_restart("sentinel-api") == "waiting"
    mon.safe_mode = True
    with patch.object(mon, "is_service_active", return_value=True):
        mon.check_all_services()
    assert mon.safe_mode is False

    # Health check detects unmounted /mnt/sentinel-data
    with patch("sentinel.watchdog.health.os.path.ismount", return_value=False), patch("sentinel.watchdog.health.Path.exists", return_value=True):
        h = get_system_health("/mnt/sentinel-data")
        assert h.mount_missing is True


# ── 7. Services ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_services_security_and_validation_regressions(tmp_path):
    # Digest escapes HTML
    html = format_digest_html({
        "period_hours": "<script>1</script>",
        "total_alerts": 1,
        "unreviewed_alerts": 1,
        "total_cameras": 1,
        "alerts_by_severity": {"<img src=x>": 1},
        "alerts_by_type": {"<b>bad</b>": 1},
        "busiest_hour": {"hour": 5, "count": 2},
    })
    assert "<script>" not in html and "<img src=x>" not in html and "<b>bad</b>" not in html

    # ONVIF discovery preserves UDP sender_ip and gates mocks
    xml = (
        '<ProbeMatches><ProbeMatch>'
        '<XAddrs>http://10.9.9.9:8080/onvif</XAddrs>'
        '</ProbeMatch></ProbeMatches>'
    )
    devs = parse_probe_matches(xml, "192.168.1.50")
    assert devs[0].ip_address == "192.168.1.50"
    assert devs[0].port == 8080
    assert WSDiscoveryScanner()._has_mock_devices() is False
    assert WSDiscoveryScanner(allow_mock=True)._has_mock_devices() is True

    # Live relay handles non-list zones/hit/focus/pt fields and enforces tenant match
    sanitized = sanitize_packet(
        {"t": "p", "zones": "bad", "focus": 123, "pt": {"inactive": "bad", "stage": "watch", "risk": 0.5, "groups": "bad"}},
        role="owner", mode="guard",
    )
    assert sanitized is not None and sanitized["zones"] == [] and sanitized["focus"] == []
    hub = LiveHub()
    v1 = LiveViewer(websocket=AsyncMock(), user_id=1, tenant_id=1, camera_id=10, role="viewer")
    v2 = LiveViewer(websocket=AsyncMock(), user_id=2, tenant_id=2, camera_id=10, role="viewer")
    with patch.object(hub, "_bind_loop"), patch("sentinel.services.live_relay.CameraChannel.start"):
        hub.admit(v1, LiveLimits(per_camera=5, per_process=10, per_user=5))
        with pytest.raises(PermissionError, match="tenant mismatch"):
            hub.admit(v2, LiveLimits(per_camera=5, per_process=10, per_user=5))

    # Active learning reads real PNG dimensions and clamps bbox
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", 640, 480) + b"\x00" * 16
    clip_thumb = tmp_path / "clips" / "1" / "t.png"
    clip_thumb.parent.mkdir(parents=True, exist_ok=True)
    clip_thumb.write_bytes(png_bytes)
    al = ActiveLearningManager(tmp_path)
    al.record_feedback(
        FeedbackSubmission(alert_id=1, camera_id=1, is_false_positive=True),
        str(clip_thumb), {"x1": 160, "y1": 120, "x2": 900, "y2": 600}, "person", 0.9, tenant_id=1,
    )
    zp = al.export_yolo_zip(1, tmp_path / "al.zip")
    with zipfile.ZipFile(zp) as zf:
        lbl = zf.read("labels/train/1.txt").decode().strip().split()
        assert 0.0 <= float(lbl[1]) <= 1.0 and 0.0 <= float(lbl[3]) <= 1.0

    # Digital twin rejects collinear and non-finite points
    with pytest.raises(ValueError, match="finite"):
        HomographyCalibrator.compute_homography_dlt(
            [[0, 0], [float("nan"), 1], [1, 1], [0, 1]],
            [[0, 0], [1, 0], [1, 1], [0, 1]],
        )
    with pytest.raises(ValueError, match="collinear"):
        HomographyCalibrator.compute_homography_dlt(
            [[0, 0], [1, 1], [2, 2], [3, 3]],
            [[0, 0], [1, 0], [1, 1], [0, 1]],
        )

    # NL search rejects unaligned and NaN vectors
    assert bytes_to_embedding(b"123") is None
    assert bytes_to_embedding(struct.pack("2f", 1.0, float("nan"))) is None

    # Re-ID prunes stale tracks, caps trajectory, returns None on error, isolates topology
    ext = ReIDFeatureExtractor()
    with patch("numpy.histogram", side_effect=RuntimeError("boom")):
        assert ext.extract(np.zeros((16, 16, 3), dtype=np.uint8)) is None
    tracker = CrossCameraTracker(max_transit_window_seconds=60.0)
    tracker.handover_manager.set_topology_edge(1, 2, min_transit_seconds=50.0, max_transit_seconds=60.0, tenant_id=1)
    assert tracker.handover_manager.evaluate_transit(1, 2, 1.0, tenant_id=1)[0] is False
    assert tracker.handover_manager.evaluate_transit(1, 2, 1.0, tenant_id=2)[0] is True
    base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    vec = np.ones(512, dtype=np.float32)
    t_rec, _, _ = tracker.process_detection(1, 1, "person", None, timestamp=base_ts, feature_vector=vec)
    for i in range(1, MAX_TRAJECTORY_LENGTH + 5):
        tracker.process_detection(1, 1, "person", None, timestamp=base_ts + timedelta(milliseconds=i), feature_vector=vec)
    assert len(t_rec.trajectory) == MAX_TRAJECTORY_LENGTH

    # Scheduler strips weekday whitespace
    assert _schedule_is_active(" 0 , 1 ", "08:00", "18:00", datetime(2026, 7, 20, 12, 0)) is True

    # Stream simulator clamps dims/fps and enforces cap
    sim = VirtualStreamSimulator(max_simulations=1)
    cfg_sim = sim.start_simulation(1, fps=500, width=99999, height=1)
    assert cfg_sim["fps"] == 60 and cfg_sim["width"] == 3840 and cfg_sim["height"] == 64
    with pytest.raises(ValueError, match="Maximum"):
        sim.start_simulation(2)

    # Heatmap ignores NaN, clamps negative to 0, decodes str fields
    fake_r = MagicMock()
    pipe = MagicMock()
    fake_r.pipeline.return_value = pipe
    record_detection(fake_r, 1, 1, float("nan"), 0.5)
    pipe.hincrby.assert_not_called()
    record_detection(fake_r, 1, 1, -0.5, -0.5)
    pipe.hincrby.assert_called_once_with("sentinel:heatmap:1:1", "0:0", 1)
    ctx_pipe = MagicMock()
    ctx_pipe.__enter__.return_value = ctx_pipe
    ctx_pipe.execute.return_value = ({"2:3": "7"}, 1)
    fake_r.pipeline.return_value = ctx_pipe
    grid = flush_to_grid(fake_r, 1, 1)
    assert grid[2][3] == 7

    # Timelapse rejects invalid camera_id
    with pytest.raises(ValueError, match="positive integer"):
        generate_timelapse(SentinelConfig(), 1, 0, [np.zeros((8, 8, 3), dtype=np.uint8)] * 5)

    # HA bridge validates MQTT prefixes and strips unsafe restream URL schemes
    with pytest.raises(ValueError, match="Invalid MQTT"):
        HomeAssistantDiscoveryBuilder.build_camera_discovery(1, "C", discovery_prefix="bad/prefix")
    disc = HomeAssistantDiscoveryBuilder.build_camera_discovery(1, "C", restream_url="javascript:alert(1)")
    assert "stream_source" not in disc["homeassistant/camera/sentinel_1/camera/config"]

    # Cellular mode rejects negative byte count and increments atomically
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'cell.db').as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            t1 = Tenant(name="T1", slug="t1")
            t2 = Tenant(name="T2", slug="t2")
            session.add_all([t1, t2])
            await session.flush()
            with pytest.raises(ValueError):
                await CellularModeManager.track_egress_bytes(session, t1.id, -5)
            assert await CellularModeManager.track_egress_bytes(session, t1.id, 100) == 100
            assert await CellularModeManager.track_egress_bytes(session, t1.id, 250) == 350

            # Digital twin rejects cross-tenant calibration
            cam1 = Camera(tenant_id=t1.id, name="C1", source_type="usb", source_uri="/dev/video0")
            fp2 = FloorPlan(
                tenant_id=t2.id,
                name="FP2",
                image_url="/x.png",
                width_meters=10.0,
                height_meters=10.0,
            )
            session.add_all([cam1, fp2])
            await session.commit()
            with pytest.raises(ValueError, match="Floor plan"):
                await DigitalTwinService().calibrate_camera(
                    session, t1.id, cam1.id, fp2.id,
                    [{"src": [0, 0], "dst": [0, 0]}, {"src": [1, 0], "dst": [1, 0]}, {"src": [1, 1], "dst": [1, 1]}, {"src": [0, 1], "dst": [0, 1]}],
                )
            # HA bridge get_or_create_config idempotency
            cfg_ha = await HomeAssistantBridgeManager().get_or_create_config(session, t1.id)
            assert cfg_ha.tenant_id == t1.id
    finally:
        await engine.dispose()
