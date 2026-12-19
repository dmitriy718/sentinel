"""Rank 40 — Required 6-axis end-to-end failure-path integration suite.

Marked ``@pytest.mark.integration_hardening`` and wired as a required CI gate.
Exercises real production modules paired with deterministic hardware abstractions
from :mod:`tests.fixtures.hardware_abstractions`:

1. Legacy Migrations & Credential Gate (pre-006/007 DB -> ``run_migrations`` ->
   ``verify_migration_postconditions`` -> ``/api/ready`` 503 -> repair -> 200).
2. Active Stream Revocation Under DB Disruption (MJPEG & WebSocket mid-stream
   DB ``OperationalError`` fail-closed termination + active logout revocation race).
3. Multi-Owner GPU Lease Expiry, Worker Pause/Resume & NVML Drift (``F-08``
   independent per-owner lease expiry, ``F-07`` worker drain/ACK + exclusive VLM
   via ``LoopbackVLMSidecarServer`` + resume, unacked ``GPUPauseTimeoutError``,
   and ``MockNVMLProbe`` drift detection).
4. Evidence Tamper Detection (DB Merkle audit proof & offline evidence bundle ZIP:
   payload edit, root mismatch, and 1-byte clip flip caught by both
   ``/api/audit/chain/proof/{seq}`` and ``verify_evidence_bundle``).
5. Biometric Privacy Deletion Outbox & Pixel-Leak Redaction (``camera.purge_deleted``
   under injected ``PermissionError`` -> ``executed_pending_finalization`` ->
   permission restored -> ``run_due_footage_changes`` -> final ``executed`` with
   verified Merkle block & 0 remaining files; plus checkerboard bystander-overlap
   pixel-leak proof on signed ``DisclosurePack`` ZIP).
6. Browser Media / WHEP Transport & Fallback Contract (``/api/stream/config`` ->
   ``POST /api/stream/ticket`` -> ``POST /api/internal/mediamtx/auth`` publish
   secret + single-use DB-revalidated WHEP read -> revoked user fails closed
   401 -> ``LiveEncoderManager`` demand-gated start/idle teardown with guaranteed
   ``SLOT_MEDIA_CODECS`` release).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import threading
import time
from typing import Any
import zipfile

import cv2
import fakeredis
import fakeredis.aioredis
import httpx
from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel.api import live as live_api
from sentinel.api import stream as stream_api
from sentinel.api import system as system_module
from sentinel.api.deps import get_db_session
from sentinel.api.stream_auth import (
    CLOSE_REVOKED,
    CLOSE_UNAVAILABLE,
)
from sentinel.config import SentinelConfig, load_config
from sentinel.faces.media import write_media
from sentinel.footage.changes import create_change_request
from sentinel.footage.executor import run_due_footage_changes
from sentinel.gpu_runtime import (
    GPU_PAUSE_KEY,
    GPUPauseTimeoutError,
    GPUWorkerCoordinator,
    SENTINEL_GPU_RESERVATION_EXP_KEY,
    SENTINEL_GPU_RESERVATION_KEY,
    SLOT_MEDIA_CODECS,
    SLOT_RTMPOSE_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMAllocationError,
    VRAMLedger,
)
from sentinel.inference.live_nvenc import (
    LiveEncoderManager,
    LiveNVENCStreamer,
    NVENCCapability,
)
from sentinel.inference.privacy_redactor import (
    PrivacyRedactor,
    build_disclosure_pack_zip,
    verify_disclosure_pack_zip,
)
from sentinel.main import app
import sentinel.main as main_module
from sentinel.migrations.postconditions import (
    verify_and_repair_camera_credentials,
    verify_migration_postconditions,
)
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import FaceRecognitionLog
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.pattern import PatternEvent, PatternEventClip
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.provenance.key_vault import (
    KeyVault,
    KeyVaultError,
    TPM2Backend,
    TPM2WrapProvider,
)
from sentinel.provenance.quorum_sig import seal_provenance_receipt
from sentinel.provenance.verifier import package_evidence_bundle, verify_evidence_bundle
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.security.merkle_audit import MerkleAuditEngine, MerkleTree, global_merkle_engine
from sentinel.services import live_relay, session_revocation
from sentinel.startup_validation import StartupValidationReport
from sentinel.storage.cleanup_outbox import (
    STATUS_COMPLETED,
    STATUS_DEAD_LETTER,
    STATUS_FAILED,
    STATUS_PENDING,
    cleanup_summary_for_action,
    outbox_health_counts,
)
from sentinel.utils.camera_source import reveal_camera_uri
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import legacy_frame_key, whep_demand_key
from tests.conftest import _make_client, _seed_base, _setup_db
from tests.fixtures.hardware_abstractions import (
    DeterministicTPM2Mock,
    HILMultiModalScenarioRunner,
    LoopbackVLMSidecarServer,
    MockCameraStreamSource,
    MockNVMLProbe,
    make_deterministic_bgr_frames,
)
from tests.footage_helpers import load_user, seed_tenant

pytestmark = pytest.mark.integration_hardening

ORIGIN_HEADERS = {"origin": "http://testserver"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _HealthyReadyRedis:
    async def ping(self) -> bool:
        return True

    async def get(self, _key: str) -> Any:
        return None

    async def mget(self, keys: list[str]) -> list[bytes]:
        return [b"ready" for _ in keys]

    async def xlen(self, _stream: str) -> int:
        return 0

    async def aclose(self) -> None:
        return None


def _checkerboard_bgr(h: int = 128, w: int = 128) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx + yy) % 2) * 255).astype(np.uint8)
    return np.stack([pat, (255 - pat).astype(np.uint8), pat], axis=-1)


def _rewrite_zip_entry(zip_path: Path, target_name: str, new_bytes: bytes) -> None:
    entries: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            entries.append((name, new_bytes if name == target_name else zf.read(name)))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


def _wait_ws_close(ws: Any, limit: int = 80) -> tuple[int, str]:
    try:
        for _ in range(limit):
            msg = ws.receive()
            if msg.get("type") == "websocket.close":
                return int(msg.get("code", 1000)), str(msg.get("reason") or "")
    except WebSocketDisconnect as exc:
        return int(exc.code), str(getattr(exc, "reason", "") or "")
    raise AssertionError("WebSocket was not closed within message limit")


class _FakeClock:
    def __init__(self, start: float = 2000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class _FakeStdin:
    def __init__(self, *, fail_write: bool = False) -> None:
        self.fail_write = fail_write
        self.chunks: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.fail_write:
            raise BrokenPipeError("simulated encoder pipe drop")
        self.chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeEncoderProc:
    def __init__(self, cmd: list[str], *, fail_write: bool = False) -> None:
        self.cmd = list(cmd)
        self.stdin = _FakeStdin(fail_write=fail_write)
        self.stderr = io.BytesIO(b"")
        self._rc: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self.terminated = True
        self._rc = 0

    def kill(self) -> None:
        self.terminated = True
        self._rc = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


# ---------------------------------------------------------------------------
# 0. Hardware Abstractions End-to-End Verification (TPM2, Camera, VLM, HIL)
# ---------------------------------------------------------------------------


def test_hardware_abstractions_tpm2_camera_vlm_hil_integration(tmp_path: Path):
    """Verify deterministic TPM2, Camera, Loopback VLM & HIL replay abstractions."""
    # 1. DeterministicTPM2Mock integrated with real TPM2WrapProvider + KeyVault
    tpm = DeterministicTPM2Mock()
    assert isinstance(tpm, TPM2Backend)
    provider = TPM2WrapProvider(tpm_backend=tpm)
    vault_dir = tmp_path / "tpm2_vault"

    vault_1 = KeyVault(key_dir=vault_dir, wrap_provider=provider)
    assert vault_1.tpm_sealed_active is True
    assert tpm.seal_calls >= 1
    signed_msg = b"sentinel-rank40-tpm2-payload"
    sig = vault_1.sign_bytes(signed_msg)
    vault_1.close()

    # Re-opening with identical PCR (0, 7) unseals cleanly and verifies signature
    vault_2 = KeyVault(
        key_dir=vault_dir,
        wrap_provider=TPM2WrapProvider(pcr_indices=(0, 7), tpm_backend=tpm),
    )
    assert vault_2.tpm_sealed_active is True
    assert vault_2.verify_bytes(signed_msg, sig, epoch_id=0) is True
    assert tpm.unseal_calls >= 1
    vault_2.close()

    # Mutating PCR 7 simulates unsigned boot / firmware tamper -> KeyVault MUST fail closed!
    tpm.extend_pcr(7, b"unsigned-secure-boot-kernel")
    with pytest.raises(KeyVaultError):
        KeyVault(
            key_dir=vault_dir,
            wrap_provider=TPM2WrapProvider(pcr_indices=(0, 7), tpm_backend=tpm),
        )

    # 2. MockCameraStreamSource deterministic PTS, drop injection & clean close
    frames = make_deterministic_bgr_frames(count=4, width=64, height=48)
    with MockCameraStreamSource(frames, fps=10.0) as cam:
        f1 = cam.next_frame()
        assert f1 is not None and f1.seq == 1 and f1.monotonic_pts_ns == 0
        assert f1.ensure_cpu_bgr().shape == (48, 64, 3)

        cam.inject_drop(1)
        assert cam.next_frame() is None  # simulated transient frame drop

        f2 = cam.next_frame()
        assert f2 is not None and f2.seq == 2 and f2.monotonic_pts_ns == 100_000_000
    assert cam.is_open is False
    assert cam.next_frame() is None

    # 3. LoopbackVLMSidecarServer real local HTTP dispatch
    def _custom_triage(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"summary": f"triage:{payload.get('incident_id')}", "severity": "high"}

    with LoopbackVLMSidecarServer(_custom_triage) as vlm:
        health = httpx.get(f"{vlm.base_url}/health", timeout=2.0)
        assert health.status_code == 200
        resp = httpx.post(vlm.url, json={"incident_id": 77, "frames": ["f1"]}, timeout=2.0)
        assert resp.status_code == 200
        assert resp.json()["summary"] == "triage:77"
        assert len(vlm.requests) == 1
        assert vlm.requests[0]["payload"]["incident_id"] == 77

    # 4. HILMultiModalScenarioRunner against production MultiModalFusionEngine
    runner = HILMultiModalScenarioRunner.from_default_fixture()
    assert len(runner.list_trial_ids()) >= 10
    results = runner.run_all()
    metrics = results["metrics"]
    assert metrics["f1"] >= 0.90
    assert metrics["false_alarm_rate"] <= 0.05
    assert metrics["degraded_mode_recall"] >= 0.90
    assert metrics["skew_rejections_total"] >= 2


# ---------------------------------------------------------------------------
# Axis 1 — Legacy Migrations & Credential Gate
# ---------------------------------------------------------------------------


async def _seed_pre_006_legacy_db_with_rtsp_and_incidents(engine: Any) -> None:
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE schema_migrations ("
            "version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE tenants ("
            "id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "slug VARCHAR(63) NOT NULL, timezone VARCHAR(64) NOT NULL DEFAULT 'UTC')"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE users ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "email VARCHAR(255) NOT NULL, role VARCHAR(32) NOT NULL DEFAULT 'owner', "
            "is_platform_admin BOOLEAN NOT NULL DEFAULT 0, "
            "token_version INTEGER NOT NULL DEFAULT 1)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE cameras ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "name VARCHAR(255) NOT NULL, source_type VARCHAR(20) NOT NULL, "
            "source_uri VARCHAR(1000) NOT NULL, deleted_at DATETIME)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE alerts ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "camera_id INTEGER NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'open', "
            "source_event_id VARCHAR(64))"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE alert_clips ("
            "id INTEGER PRIMARY KEY, alert_id INTEGER NOT NULL, "
            "created_at DATETIME)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE incidents ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "title VARCHAR(200) NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'open', "
            "severity VARCHAR(20) NOT NULL DEFAULT 'medium', "
            "alert_ids TEXT)"
        )
        await conn.execute(
            text(
                "INSERT INTO schema_migrations(version, applied_at) "
                "VALUES (:version, '2026-01-01T00:00:00+00:00')"
            ),
            [{"version": f"{v:03d}"} for v in range(2, 6)],
        )
        await conn.exec_driver_sql(
            "INSERT INTO tenants(id, name, slug) VALUES (1, 'Legacy Corp', 'legacy-corp')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO users(id, tenant_id, email, role, is_platform_admin) "
            "VALUES (1, 1, 'owner@legacy.test', 'owner', 0)"
        )
        await conn.exec_driver_sql(
            """
            INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) VALUES
                (1, 1, 'Front Gate', 'rtsp', 'rtsp://admin:axis1-legacy-pw@10.20.0.5:554/h264'),
                (2, 1, 'Local USB', 'usb', '/dev/video0')
            """
        )
        await conn.exec_driver_sql(
            "INSERT INTO alerts(id, tenant_id, camera_id) VALUES (10, 1, 1), (11, 1, 1)"
        )
        await conn.exec_driver_sql(
            """
            INSERT INTO incidents(id, tenant_id, title, alert_ids) VALUES
                (1, 1, 'Valid Legacy Incident', '[10, 11]'),
                (2, 1, 'Malformed Legacy Incident', '{broken-json')
            """
        )


@pytest.mark.asyncio
async def test_axis1_legacy_migrations_credential_gate_and_ready_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Axis 1: Pre-006/007 legacy DB -> run_migrations -> postconditions -> /api/ready 503 -> repair -> 200."""
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    cfg = SentinelConfig(
        environment="test",
        storage={"data_dir": str(tmp_path), "clips_dir": str(tmp_path / "clips")},
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: cfg)
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyReadyRedis(),
    )

    db_path = tmp_path / "axis1_legacy.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        await _seed_pre_006_legacy_db_with_rtsp_and_incidents(engine)
        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("006") :])

        # Verify valid incident links backfilled, malformed quarantined, RTSP encrypted
        async with engine.connect() as conn:
            links = (
                await conn.exec_driver_sql(
                    "SELECT incident_id, alert_id FROM incident_alerts ORDER BY incident_id, alert_id"
                )
            ).fetchall()
            assert [tuple(r) for r in links] == [(1, 10), (1, 11)]

            stored_uri = (
                await conn.exec_driver_sql("SELECT source_uri FROM cameras WHERE id = 1")
            ).scalar_one()
            assert stored_uri.startswith("enc:v1:")
            assert reveal_camera_uri(stored_uri) == "rtsp://admin:axis1-legacy-pw@10.20.0.5:554/h264"

        report = await verify_migration_postconditions(engine)
        checks_by_name = {c.name: c for c in report.checks}
        assert checks_by_name["migration_006_incident_backfill"].ok is False
        assert checks_by_name["migration_006_incident_backfill"].details["malformed_incident_ids"] == [2]
        assert checks_by_name["migration_007_camera_credentials"].ok is True

        # Ensure full ORM tables exist so /api/ready checks all operational tables cleanly
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Simulate an unresolved plaintext RTSP camera introduced out-of-band
            await conn.exec_driver_sql(
                "INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) "
                "VALUES (3, 1, 'Exposed Dock', 'rtsp', 'rtsp://admin:never-leak-axis1@10.20.0.9:554/s1')"
            )

        prev_engine = getattr(app.state, "engine", None)
        prev_report = getattr(app.state, "startup_validation", None)
        app.state.engine = engine
        app.state.startup_validation = StartupValidationReport(
            ok=True,
            role="api",
            environment="test",
            checked_at="2026-12-19T00:00:00+00:00",
            findings=[],
        )
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anon:
                blocked = await anon.get("/api/ready")
                assert blocked.status_code == 503
                blocked_body = blocked.json()
                assert blocked_body["status"] == "degraded"
                assert blocked_body["credential_protection"] == "unresolved"
                assert blocked_body["unresolved_camera_count"] == 1
                assert "never-leak-axis1" not in blocked.text

                # Repair plaintext credential -> /api/ready recovers to 200
                repair = await verify_and_repair_camera_credentials(engine, repair=True)
                assert repair["ok"] is True
                assert repair["repaired"] == 1

                recovered = await anon.get("/api/ready")
                assert recovered.status_code == 200
                ok_body = recovered.json()
                assert ok_body["status"] == "ok"
                assert ok_body["credential_protection"] == "verified"
                assert ok_body["unresolved_camera_count"] == 0
        finally:
            app.state.engine = prev_engine
            app.state.startup_validation = prev_report
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Axis 2 — Active Stream Revocation Under DB Disruption & Logout Race
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_axis2_mjpeg_midstream_db_error_and_logout_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Axis 2a: Active MJPEG stream fails closed (0 frames after error/revocation)."""
    db_path = tmp_path / "axis2_mjpeg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream_api,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )

    try:
        async with factory() as session:
            tenant = Tenant(name="Stream Corp", slug="stream-corp")
            session.add(tenant)
            await session.flush()
            user = User(
                tenant_id=tenant.id,
                email="op@stream.test",
                password_hash=hash_password("Password123!"),
                role="owner",
                token_version=1,
            )
            cam = Camera(
                tenant_id=tenant.id,
                name="Lobby Cam",
                source_type="usb",
                source_uri="/dev/video0",
            )
            session.add_all([user, cam])
            await session.flush()
            auth_sess = AuthSession(
                user_id=user.id,
                refresh_token_hash="1" * 64,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            session.add(auth_sess)
            await session.commit()
            tenant_id, user_id, cam_id, sid = tenant.id, user.id, cam.id, auth_sess.id

        transient_sync = fakeredis.FakeRedis(server=transient_server)
        transient_sync.set(legacy_frame_key(cam_id), b"\xff\xd8frame-ok", ex=30)

        payload = {
            "user_id": user_id,
            "tenant_id": tenant_id,
            "camera_id": cam_id,
            "purpose": "stream",
            "role": "owner",
            "token_version": 1,
            "sid": sid,
            "exp": time.time() + 3600,
        }

        # 1. Mid-stream DB OperationalError -> immediate fail-closed termination (0 frames after error)
        gen_db = stream_api._mjpeg_generator(
            cam_id, ticket_payload=payload, db_bind=engine, recheck_interval_s=0.05
        )
        first = await asyncio.wait_for(gen_db.__anext__(), timeout=2.0)
        assert b"\xff\xd8frame-ok" in first

        orig_execute = AsyncSession.execute

        async def _db_down(*_a: Any, **_k: Any) -> Any:
            raise OperationalError("SELECT 1", {}, Exception("db connection dropped"))

        monkeypatch.setattr(AsyncSession, "execute", _db_down)
        await asyncio.sleep(0.08)
        transient_sync.set(legacy_frame_key(cam_id), b"\xff\xd8must-not-deliver", ex=30)

        post_error_frames = 0
        async for _chunk in gen_db:
            post_error_frames += 1
        assert post_error_frames == 0
        await gen_db.aclose()

        # Restore DB execute for logout revocation check
        monkeypatch.setattr(AsyncSession, "execute", orig_execute)

        # 2. Active MJPEG logout revocation -> immediate termination (0 frames after revoke)
        transient_sync.set(legacy_frame_key(cam_id), b"\xff\xd8before-logout", ex=30)
        gen_logout = stream_api._mjpeg_generator(
            cam_id, ticket_payload=payload, db_bind=engine, recheck_interval_s=0.05
        )
        first_logout = await asyncio.wait_for(gen_logout.__anext__(), timeout=2.0)
        assert b"\xff\xd8before-logout" in first_logout

        async with factory() as session:
            await session.execute(
                update(AuthSession)
                .where(AuthSession.id == sid)
                .values(revoked_at=datetime.now(timezone.utc))
            )
            await session.commit()

        await asyncio.sleep(0.08)
        transient_sync.set(legacy_frame_key(cam_id), b"\xff\xd8after-logout-forbidden", ex=30)
        post_logout_frames = 0
        async for _chunk in gen_logout:
            post_logout_frames += 1
        assert post_logout_frames == 0
        await gen_logout.aclose()
    finally:
        await engine.dispose()


def test_axis2_websocket_midstream_db_error_4503_and_logout_revocation_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Axis 2b: Active WebSocket closes 4503 on DB OperationalError and 4401 on logout race."""
    from sentinel.services.live_identity import reset_identity_engine, set_identity_engine

    db_path = tmp_path / "axis2_ws.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("SENTINEL_DATABASE__URL", db_url)
    engine = create_async_engine(db_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed() -> dict[str, int]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            tenant = Tenant(name="WS Corp", slug="ws-corp")
            session.add(tenant)
            await session.flush()
            user = User(
                tenant_id=tenant.id,
                email="ws@corp.test",
                password_hash=hash_password("Password123!"),
                role="owner",
                token_version=1,
            )
            cam = Camera(
                tenant_id=tenant.id,
                name="WS Cam",
                source_type="usb",
                source_uri="/dev/video0",
            )
            session.add_all([user, cam])
            await session.flush()
            s1 = AuthSession(
                user_id=user.id,
                refresh_token_hash="a" * 64,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            s2 = AuthSession(
                user_id=user.id,
                refresh_token_hash="b" * 64,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            session.add_all([s1, s2])
            await session.commit()
            return {
                "tenant_id": tenant.id,
                "user_id": user.id,
                "cam_id": cam.id,
                "sid_db": s1.id,
                "sid_logout": s2.id,
            }

    ids = asyncio.run(_seed())
    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()

    async def override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_db
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(live_api, "_main_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream_api,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    live_relay.reset_hub(
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
        lambda: fakeredis.aioredis.FakeRedis(server=main_server),
    )
    monkeypatch.setattr(session_revocation, "_publish_remote", lambda _ids: None)
    stream_api.local_tickets.clear()
    set_identity_engine(engine)

    cfg = load_config()
    cfg.streaming.live_revalidate_seconds = 0.15
    monkeypatch.setattr(live_api, "load_config", lambda: cfg)

    orig_execute = AsyncSession.execute

    try:
        with TestClient(app) as client:
            # 1. Mid-stream DB OperationalError -> explicit WebSocket close 4503 (CLOSE_UNAVAILABLE)
            tk_db = stream_api.issue_ticket(
                {
                    "user_id": ids["user_id"],
                    "tenant_id": ids["tenant_id"],
                    "camera_id": ids["cam_id"],
                    "purpose": "live",
                    "role": "owner",
                    "token_version": 1,
                    "sid": ids["sid_db"],
                }
            )
            with client.websocket_connect(
                f"/ws/live/{ids['cam_id']}?ticket={tk_db}", headers=ORIGIN_HEADERS
            ) as ws:
                hello = ws.receive_json()
                assert hello["t"] == "hello"

                async def _boom(*_a: Any, **_k: Any) -> Any:
                    raise OperationalError("SELECT 1", {}, Exception("simulated DB outage"))

                monkeypatch.setattr(AsyncSession, "execute", _boom)
                code, reason = _wait_ws_close(ws)
                assert code == CLOSE_UNAVAILABLE
                assert "unavailable" in reason.lower()

            monkeypatch.setattr(AsyncSession, "execute", orig_execute)

            # 2. Active WebSocket logout revocation race -> immediate close 4401 (CLOSE_REVOKED)
            tk_logout = stream_api.issue_ticket(
                {
                    "user_id": ids["user_id"],
                    "tenant_id": ids["tenant_id"],
                    "camera_id": ids["cam_id"],
                    "purpose": "live",
                    "role": "owner",
                    "token_version": 1,
                    "sid": ids["sid_logout"],
                }
            )
            with client.websocket_connect(
                f"/ws/live/{ids['cam_id']}?ticket={tk_logout}", headers=ORIGIN_HEADERS
            ) as ws:
                hello2 = ws.receive_json()
                assert hello2["t"] == "hello"

                # Concurrently revoke the AuthSession in DB and emit revocation signal
                async def _revoke_session() -> None:
                    async with factory() as db:
                        await db.execute(
                            update(AuthSession)
                            .where(AuthSession.id == ids["sid_logout"])
                            .values(revoked_at=datetime.now(timezone.utc))
                        )
                        await db.commit()

                asyncio.run(_revoke_session())
                session_revocation.publish_revocations([ids["user_id"]])

                code, _reason = _wait_ws_close(ws)
                assert code == CLOSE_REVOKED
    finally:
        monkeypatch.setattr(AsyncSession, "execute", orig_execute)
        reset_identity_engine()
        app.dependency_overrides.clear()
        live_relay.reset_hub()
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# Axis 3 — Multi-Owner GPU Lease Expiry, Worker Pause/Resume & NVML Drift
# ---------------------------------------------------------------------------


def test_axis3_gpu_lease_expiry_worker_pause_resume_and_nvml_drift():
    """Axis 3: F-08 independent lease expiry, F-07 pause/VLM/resume, unacked timeout & NVML drift."""
    r = fakeredis.FakeRedis()
    gpu_uuid = "gpu-0"
    now = [100.0]

    # --- Part A: F-08 Multi-owner lease expiry ---
    ledger_a = VRAMLedger(
        total_memory_mb=8192, device_index=0, clock=lambda: now[0], owner_id="proc-a:101:aaaa"
    )
    ledger_b = VRAMLedger(
        total_memory_mb=8192, device_index=0, clock=lambda: now[0], owner_id="proc-b:202:bbbb"
    )
    ledger_c = VRAMLedger(
        total_memory_mb=8192, device_index=0, clock=lambda: now[0], owner_id="proc-c:303:cccc"
    )

    assert ledger_a.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_a:yolo", 1500, ttl_s=30.0) == 1500
    assert ledger_b.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_b:yolo", 500, ttl_s=30.0) == 500

    # Slot budget (2048 MB) is full while both A and B are alive
    with pytest.raises(VRAMAllocationError, match="exhausted"):
        ledger_c.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_c:yolo", 1500, ttl_s=30.0)

    # Process A crashes; Process B renews ONLY its own lease at t=120 -> B expires at 150, A stays at 130
    now[0] = 120.0
    assert ledger_b.renew_own_redis_leases(r, ttl_s=30.0) == 1
    exp_key = SENTINEL_GPU_RESERVATION_EXP_KEY.format(gpu_uuid=gpu_uuid)
    assert r.zscore(exp_key, f"{SLOT_YOLO_PYTORCH}|worker_a:yolo") == pytest.approx(130.0)
    assert r.zscore(exp_key, f"{SLOT_YOLO_PYTORCH}|worker_b:yolo") == pytest.approx(150.0)

    # t=135: A's stale 1500 MB lease expires independently; C prunes A and admits 1500 MB while B stays live
    now[0] = 135.0
    assert ledger_c.coordinate_redis_slot(r, SLOT_YOLO_PYTORCH, "worker_c:yolo", 1500, ttl_s=30.0) == 1500
    key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid=gpu_uuid)
    assert r.hget(key, f"{SLOT_YOLO_PYTORCH}|worker_a:yolo") is None
    assert int(r.hget(key, f"{SLOT_YOLO_PYTORCH}|worker_b:yolo")) == 500
    assert int(r.hget(key, f"{SLOT_YOLO_PYTORCH}|worker_c:yolo")) == 1500

    # --- Part B: F-07 Live worker pause/drain ACK -> exclusive VLM -> resume ---
    r_coord = fakeredis.FakeRedis()
    coordinator = GPUWorkerCoordinator(r_coord, gpu_uuid=gpu_uuid)
    live_ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    live_ledger.reserve(SLOT_YOLO_PYTORCH, "yolo_main", 1800)
    live_ledger.reserve(SLOT_RTMPOSE_ORT, "rtmpose_main", 448)

    coordinator.register_worker("inference-1", role="inference", pid=1111, ttl_s=30.0)
    coordinator.register_worker("faces-1", role="faces", pid=2222, ttl_s=30.0)

    stop_event = threading.Event()
    saw_pause = {"inference-1": False, "faces-1": False}
    resumed = {"inference-1": threading.Event(), "faces-1": threading.Event()}
    drained = {"inference-1": 0, "faces-1": 0}

    def _worker_loop(wid: str) -> None:
        wcoord = GPUWorkerCoordinator(r_coord, gpu_uuid=gpu_uuid)
        while not stop_event.is_set():
            paused = wcoord.ack_pause_if_requested(wid, drain_fn=lambda: drained.__setitem__(wid, drained[wid] + 1))
            if paused:
                saw_pause[wid] = True
            elif saw_pause[wid]:
                resumed[wid].set()
            time.sleep(0.01)

    threads = [
        threading.Thread(target=_worker_loop, args=("inference-1",), daemon=True),
        threading.Thread(target=_worker_loop, args=("faces-1",), daemon=True),
    ]
    for t in threads:
        t.start()

    try:
        with LoopbackVLMSidecarServer() as vlm_server:
            with live_ledger.suspend_for_exclusive(
                coordinator,
                requester="edge-vlm-triage",
                reason="axis3_triage",
                deadline_s=2.0,
                poll_interval_s=0.01,
            ) as grant:
                assert set(grant.acked_workers.keys()) == {"inference-1", "faces-1"}
                assert drained == {"inference-1": 1, "faces-1": 1}
                assert live_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0
                assert live_ledger.allocate_vlm("edge_vlm", 3200, suspend_mode=True) == 3200
                vlm_resp = httpx.post(vlm_server.url, json={"frames": ["f1", "f2"]}, timeout=2.0)
                assert vlm_resp.status_code == 200
                live_ledger.release_vlm("edge_vlm")

        # Pause released, reservations restored, workers resumed
        assert r_coord.get(GPU_PAUSE_KEY.format(gpu_uuid=gpu_uuid)) is None
        assert live_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 1800
        assert live_ledger.slot(SLOT_RTMPOSE_ORT).allocated_mb == 448
        assert resumed["inference-1"].wait(timeout=1.5)
        assert resumed["faces-1"].wait(timeout=1.5)
    finally:
        stop_event.set()
        for t in threads:
            t.join(timeout=2.0)

    # --- Part C: Unacked worker fails closed with GPUPauseTimeoutError ---
    r_hang = fakeredis.FakeRedis()
    hang_now = [500.0]
    hang_coord = GPUWorkerCoordinator(
        r_hang,
        gpu_uuid=gpu_uuid,
        clock=lambda: hang_now[0],
        sleep_fn=lambda dt: hang_now.__setitem__(0, hang_now[0] + dt),
    )
    hang_coord.register_worker("hung-worker-9", role="inference", pid=9999, ttl_s=30.0)
    hang_ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    hang_ledger.reserve(SLOT_YOLO_PYTORCH, "yolo_main", 1800)

    with pytest.raises(GPUPauseTimeoutError):
        with hang_ledger.suspend_for_exclusive(
            hang_coord,
            requester="edge-vlm",
            reason="timeout_check",
            deadline_s=0.1,
            poll_interval_s=0.02,
        ):
            pass  # pragma: no cover

    # Live reservations preserved and pause key cleaned up on timeout
    assert hang_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 1800
    assert r_hang.get(GPU_PAUSE_KEY.format(gpu_uuid=gpu_uuid)) is None

    # --- Part D: MockNVMLProbe drift & thermal mutation detection ---
    probe = MockNVMLProbe(vram_total_mb=8151.0, vram_used_mb=1200.0, temp_c=48.0, power_w=24.0)
    drift_ledger = VRAMLedger(total_memory_mb=8151, device_index=0)
    drift_ledger.reserve(SLOT_YOLO_PYTORCH, "yolo_main", 1200)

    clean_rec = drift_ledger.reconcile_with_nvml(probe_fn=probe, drift_warn_mb=512)
    assert clean_rec["nvml_available"] is True
    assert clean_rec["drift_mb"] == pytest.approx(0.0)
    assert clean_rec["untracked_vram_warning"] is False

    # Inject untracked VRAM leak + thermal rise via MockNVMLProbe
    probe.add_vram_mb(950.0)
    probe.set_temp_c(85.0)
    drifted = drift_ledger.reconcile_with_nvml(probe_fn=probe, drift_warn_mb=512)
    assert drifted["nvml_available"] is True
    assert drifted["drift_mb"] == pytest.approx(950.0)
    assert drifted["untracked_vram_warning"] is True
    assert probe.snapshot().temp_c == pytest.approx(85.0)


# ---------------------------------------------------------------------------
# Axis 4 — Evidence Tamper Detection (DB & Offline Bundle)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_axis4_evidence_tamper_detection_db_and_offline_bundle(tmp_path: Path):
    """Axis 4: Payload edit, root mismatch & 1-byte clip flip caught in DB proof & offline bundle."""
    engine = await _setup_db()
    tenant, _user, camera = await _seed_base(engine)

    try:
        # 1. Build clean Merkle chain, epoch seal, provenance receipt & offline evidence ZIP
        rot = HardwareRootOfTrust(key_dir=tmp_path / "rot_vault")
        merkle = MerkleAuditEngine(rot=rot)
        clip_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomAXIS4_EVIDENCE_BYTES"
        clip_sha256 = hashlib.sha256(clip_bytes).hexdigest()
        clip_path = tmp_path / "axis4_clip.mp4"
        clip_path.write_bytes(clip_bytes)

        async for session in get_session(engine):
            receipt = await seal_provenance_receipt(
                session,
                tenant_id=tenant.id,
                camera_id=camera.id,
                clip_path=str(clip_path),
                clip_sha256=clip_sha256,
                gop_count=2,
                gop_merkle_root="a" * 64,
                sei_chain_head="b" * 64,
                sei_chain_valid=True,
                alert_id=101,
                rot=rot,
            )
            await merkle.append_block(
                session,
                tenant_id=tenant.id,
                action="evidence.prelude",
                payload={"camera_id": camera.id},
                actor_id=1,
            )
            target_block = await merkle.append_block(
                session,
                tenant_id=tenant.id,
                action="evidence.clip_sealed",
                payload={"alert_id": 101, "clip_sha256": clip_sha256},
                actor_id=1,
            )
            await merkle.append_block(
                session,
                tenant_id=tenant.id,
                action="evidence.epilogue",
                payload={"camera_id": camera.id},
                actor_id=1,
            )
            seal = await merkle.seal_epoch(session, tenant_id=tenant.id, start_seq=1, end_seq=3)

            all_blocks = list(
                (
                    await session.execute(
                        select(MerkleAuditBlock)
                        .where(MerkleAuditBlock.tenant_id == tenant.id)
                        .order_by(MerkleAuditBlock.sequence_number.asc())
                    )
                )
                .scalars()
                .all()
            )
            tree = MerkleTree([b.block_hash for b in all_blocks])
            merkle_proof = {
                "sequence_number": target_block.sequence_number,
                "block_hash": target_block.block_hash,
                "merkle_root": seal.merkle_root,
                "proof_path": tree.get_proof(1),
            }

        bundle_zip = tmp_path / "axis4_bundle.zip"
        package_evidence_bundle(
            bundle_zip,
            clip_path=clip_path,
            receipt=receipt,
            public_key_pem=rot.public_key_pem,
            merkle_proof=merkle_proof,
            epoch_seal=seal,
            audit_block=target_block,
        )

        # Clean offline bundle passes all checks
        clean_offline = verify_evidence_bundle(bundle_zip, public_key_pem=rot.public_key_pem)
        assert clean_offline.valid is True
        assert clean_offline.clip_sha256_valid is True
        assert clean_offline.receipt_signature_valid is True
        assert clean_offline.block_hash_valid is True
        assert clean_offline.merkle_inclusion_valid is True
        assert clean_offline.seal_signature_valid is True

        # Clean DB proof passes via /api/audit/chain/proof/2
        # (Seal with global_merkle_engine for API verification using global RoT)
        engine_api = await _setup_db()
        tenant_api, _u_api, _c_api = await _seed_base(engine_api)
        try:
            async for session in get_session(engine_api):
                for idx in range(3):
                    await global_merkle_engine.append_block(
                        session,
                        tenant_id=tenant_api.id,
                        action=f"evidence.step_{idx + 1}",
                        payload={"step": idx + 1},
                        actor_id=1,
                    )
                await global_merkle_engine.seal_epoch(
                    session, tenant_id=tenant_api.id, start_seq=1, end_seq=3
                )

            client = await _make_client(engine_api)
            try:
                ok_proof = await client.get("/api/audit/chain/proof/2")
                assert ok_proof.status_code == 200
                ok_data = ok_proof.json()
                assert ok_data["valid"] is True
                assert ok_data["block_hash_valid"] is True
                assert ok_data["root_matches_seal"] is True

                # DB tamper: bypass triggers and mutate payload_json on block 2
                async with engine_api.begin() as conn:
                    await conn.exec_driver_sql("DROP TRIGGER IF EXISTS merkle_audit_blocks_no_update")
                    await conn.execute(
                        text(
                            "UPDATE merkle_audit_blocks SET payload_json = :payload "
                            "WHERE tenant_id = :tid AND sequence_number = 2"
                        ),
                        {"payload": json.dumps({"step": 999, "tampered": True}), "tid": tenant_api.id},
                    )

                bad_proof = await client.get("/api/audit/chain/proof/2")
                assert bad_proof.status_code == 200
                bad_data = bad_proof.json()
                assert bad_data["valid"] is False
                assert bad_data["block_hash_valid"] is False
                assert bad_data["root_matches_seal"] is False
            finally:
                await client.aclose()
                app.dependency_overrides.clear()
        finally:
            await engine_api.dispose()

        # Offline tamper 1: payload edit in merkle_proof.json["block"] -> block_hash_valid=False
        payload_tampered = tmp_path / "tampered_payload.zip"
        payload_tampered.write_bytes(bundle_zip.read_bytes())
        with zipfile.ZipFile(payload_tampered, "r") as zf:
            mp_blk_doc = json.loads(zf.read("merkle_proof.json").decode("utf-8"))
        mp_blk_doc["block"]["payload_json"] = json.dumps(
            {"alert_id": 101, "clip_sha256": "0" * 64}, sort_keys=True
        )
        _rewrite_zip_entry(
            payload_tampered,
            "merkle_proof.json",
            json.dumps(mp_blk_doc, sort_keys=True).encode("utf-8"),
        )
        rep_payload = verify_evidence_bundle(payload_tampered, public_key_pem=rot.public_key_pem)
        assert rep_payload.valid is False
        assert rep_payload.block_hash_valid is False

        # Offline tamper 2: root mismatch in merkle_proof.json -> merkle_inclusion_valid=False
        root_tampered = tmp_path / "tampered_root.zip"
        root_tampered.write_bytes(bundle_zip.read_bytes())
        with zipfile.ZipFile(root_tampered, "r") as zf:
            mp_doc = json.loads(zf.read("merkle_proof.json").decode("utf-8"))
        mp_doc["merkle_root"] = "f" * 64
        _rewrite_zip_entry(
            root_tampered,
            "merkle_proof.json",
            json.dumps(mp_doc, sort_keys=True).encode("utf-8"),
        )
        rep_root = verify_evidence_bundle(root_tampered, public_key_pem=rot.public_key_pem)
        assert rep_root.valid is False
        assert rep_root.merkle_inclusion_valid is False

        # Offline tamper 3: 1-byte flip in clip file -> clip_sha256_valid=False
        clip_tampered = tmp_path / "tampered_clip.zip"
        clip_tampered.write_bytes(bundle_zip.read_bytes())
        with zipfile.ZipFile(clip_tampered, "r") as zf:
            clip_member = next(m for m in zf.namelist() if m.endswith(".mp4"))
            mutated_clip = bytearray(zf.read(clip_member))
        mutated_clip[-1] ^= 0x01
        _rewrite_zip_entry(clip_tampered, clip_member, bytes(mutated_clip))
        rep_clip = verify_evidence_bundle(clip_tampered, public_key_pem=rot.public_key_pem)
        assert rep_clip.valid is False
        assert rep_clip.clip_sha256_valid is False
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Axis 5 — Biometric Privacy Deletion Outbox & Pixel-Leak Redaction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_axis5_biometric_privacy_deletion_outbox_and_pixel_leak_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Axis 5: PermissionError outbox retry -> final EXECUTED + Merkle; checkerboard zero-leak DisclosurePack."""
    # --- Part A: Biometric privacy deletion outbox retry -> final EXECUTED ---
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(
            engine, "axis5-privacy", [("owner@axis5.test", "owner")]
        )
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")
        config.redis.url = "redis://127.0.0.1:1/0"

        face_ref = f"log:{cam_id}:evt-axis5"
        thumb_path = Path(
            write_media(config.storage.faces_dir, tenant_id, "log", face_ref, b"\xff\xd8face-biometric")
        )
        clip_path = Path(config.storage.clips_dir) / str(tenant_id) / "axis5_pattern.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"pattern-clip-bytes")
        assert thumb_path.is_file() and clip_path.is_file()

        async for session in get_session(engine):
            cam = await session.get(Camera, cam_id)
            cam.deleted_at = datetime.now(timezone.utc)
            session.add(
                FaceRecognitionLog(
                    tenant_id=tenant_id,
                    camera_id=cam_id,
                    confidence=0.91,
                    is_recognized=True,
                    thumbnail_path=face_ref,
                    legal_hold=False,
                )
            )
            pe = PatternEvent(
                tenant_id=tenant_id,
                camera_id=cam_id,
                source_msg_id="msg-axis5-1",
                pattern="contact_impulse",
                stage="timeline",
                severity="low",
                score=0.78,
                threshold=0.70,
                model="test-model",
                scorer_version="1.0",
                capture_ts=1_700_000_000.0,
            )
            session.add(pe)
            await session.flush()
            session.add(
                PatternEventClip(
                    tenant_id=tenant_id,
                    event_id=pe.id,
                    path=str(clip_path),
                    sha256="a" * 64,
                )
            )
            await session.commit()

        owner = await load_user(engine, users["owner@axis5.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, owner, "camera.purge_deleted")
            await session.commit()
            request_id = req.id

        # Inject PermissionError on face thumbnail unlink
        orig_unlink = Path.unlink
        deny_unlink = True

        def _flaky_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            if deny_unlink and self == thumb_path:
                raise PermissionError("simulated EACCES on biometric mount")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", _flaky_unlink)

        assert await run_due_footage_changes(engine, config) == 1
        assert thumb_path.exists()

        async for session in get_session(engine):
            pending = await session.get(FootageChangeRequest, request_id)
            assert pending.status == "executed_pending_finalization"
            assert pending.result["finalization_verified"] is False
            assert pending.result["media_cleanup_failed"] == 1
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 1,
                STATUS_DEAD_LETTER: 0,
            }

        # Restore permission -> run_due_footage_changes advances to final EXECUTED with verified Merkle block
        deny_unlink = False
        reconciled_count = await run_due_footage_changes(
            engine, config, now=datetime.now(timezone.utc) + timedelta(minutes=2)
        )
        assert reconciled_count == 1

        async for session in get_session(engine):
            final_req = await session.get(FootageChangeRequest, request_id)
            assert final_req.status == "executed"
            assert final_req.result["finalization_verified"] is True
            assert final_req.result["media_removed"] is True

            summary = await cleanup_summary_for_action(session, request_id)
            assert summary["all_completed"] is True
            assert summary["merkle_block_seq"] is not None
            assert all(item["status"] == STATUS_COMPLETED for item in summary["items"])

            # Verify corresponding MerkleAuditBlock exists in DB for this tenant
            blk = (
                await session.execute(
                    select(MerkleAuditBlock).where(
                        MerkleAuditBlock.tenant_id == tenant_id,
                        MerkleAuditBlock.sequence_number == summary["merkle_block_seq"],
                    )
                )
            ).scalar_one_or_none()
            assert blk is not None

        assert not thumb_path.exists()
        assert not clip_path.exists()
        assert list((tmp_path / "faces").rglob("*.jpg.enc")) == []
        assert list((tmp_path / "clips").rglob("*.mp4")) == []
    finally:
        await engine.dispose()

    # --- Part B: Checkerboard bystander-overlap pixel-leak proof on DisclosurePack ---
    rot = HardwareRootOfTrust(key_dir=tmp_path / "disclosure_rot")
    block = 16
    redactor = PrivacyRedactor(pixel_block=block)
    checker = _checkerboard_bgr(128, 128)
    # 50% overlap between bystander box [16:80, 16:80] and exempt subject box [16:80, 48:80]
    bystander_box = (16, 16, 80, 80)
    exempt_box = (48, 16, 80, 80)

    pack_zip = tmp_path / "axis5_disclosure.zip"
    meta = build_disclosure_pack_zip(
        pack_zip,
        incident_id=505,
        legal_basis="court_order",
        recipient_identifier="counsel@example.org",
        raw_frames_bgr=[checker],
        redact_boxes_per_frame=[[bystander_box]],
        exempt_boxes_per_frame=[[exempt_box]],
        redactor=redactor,
        rot=rot,
        pack_id=505,
        tenant_id=1,
    )
    assert meta["total_frames"] == 1
    assert meta["total_redacted_regions"] == 1

    verified = verify_disclosure_pack_zip(pack_zip, public_key_pem=rot.public_key_pem)
    assert verified.valid is True
    assert verified.signature_valid is True
    assert verified.frames_valid is True

    # Decode exported PNG from DisclosurePack ZIP and prove zero pixel leakage in non-exempt bystander cells
    with zipfile.ZipFile(pack_zip, "r") as zf:
        png_bytes = zf.read("frame_0001_redacted.png")
    decoded = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == (128, 128, 3)

    # Non-exempt bystander half [16:80, 16:48]: every 16x16 cell must have ZERO intra-cell variance
    for cy in range(16, 80, block):
        for cx in range(16, 48, block):
            cell = decoded[cy : cy + block, cx : cx + block]
            for ch in range(3):
                assert int(cell[:, :, ch].max()) - int(cell[:, :, ch].min()) == 0
                assert abs(float(cell[:, :, ch].mean()) - 127.5) <= 1.0

    # Exempt subject half [16:80, 48:80]: bit-for-bit preserved
    assert np.array_equal(decoded[16:80, 48:80], checker[16:80, 48:80])


# ---------------------------------------------------------------------------
# Axis 6 — Browser Media / WHEP Transport & Fallback Contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_axis6_whep_transport_revocation_and_live_encoder_vram_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Axis 6: /api/stream/config -> WHEP ticket -> mediamtx auth -> revoked user 401 -> LiveEncoderManager VRAM release."""
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)

    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream_api,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    stream_api.local_tickets.clear()

    publish_secret = "axis6-mediamtx-publish-secret-99"
    monkeypatch.setenv("SENTINEL_STREAMING__MEDIAMTX_PUBLISH_SECRET", publish_secret)

    client = await _make_client(engine)
    try:
        # 1. /api/stream/config returns transport & viewer contract
        cfg_res = await client.get("/api/stream/config")
        assert cfg_res.status_code == 200
        cfg_body = cfg_res.json()
        assert cfg_body["live_transport"] in {"websocket", "whep"}
        assert int(cfg_body["max_viewers_per_camera"]) >= 1

        # 2. MediaMTX publish auth requires shared secret + internal IP
        bad_pub = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{camera.id}",
                "action": "publish",
                "protocol": "rtsp",
                "password": "wrong-password",
                "query": "",
                "ip": "172.28.0.5",
            },
        )
        assert bad_pub.status_code == 403

        ok_pub = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{camera.id}",
                "action": "publish",
                "protocol": "rtsp",
                "user": "sentinel",
                "password": publish_secret,
                "query": "",
                "ip": "172.28.0.5",
            },
        )
        assert ok_pub.status_code == 200
        assert ok_pub.json() == {"authorized": True}

        # 3. Single-use DB-revalidated WHEP read ticket
        tk_res = await client.post(
            "/api/stream/ticket",
            json={"camera_id": camera.id, "purpose": "whep"},
        )
        assert tk_res.status_code == 200
        whep_ticket = tk_res.json()["ticket"]

        first_read = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{camera.id}",
                "action": "read",
                "protocol": "whep",
                "query": f"ticket={whep_ticket}",
                "ip": "172.28.0.10",
            },
        )
        assert first_read.status_code == 200
        transient_sync = fakeredis.FakeRedis(server=transient_server)
        assert transient_sync.get(whep_demand_key(camera.id)) == b"1"

        # Replay of consumed single-use ticket fails closed (401)
        replay_read = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{camera.id}",
                "action": "read",
                "protocol": "whep",
                "query": f"ticket={whep_ticket}",
                "ip": "172.28.0.10",
            },
        )
        assert replay_read.status_code == 401

        # 4. Revoked user with fresh WHEP ticket fails closed (401)
        tk_res2 = await client.post(
            "/api/stream/ticket",
            json={"camera_id": camera.id, "purpose": "whep"},
        )
        assert tk_res2.status_code == 200
        revoked_ticket = tk_res2.json()["ticket"]

        async for session in get_session(engine):
            await session.execute(
                update(User).where(User.id == user.id).values(is_active=False)
            )
            await session.commit()

        revoked_read = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{camera.id}",
                "action": "read",
                "protocol": "whep",
                "query": f"ticket={revoked_ticket}",
                "ip": "172.28.0.10",
            },
        )
        assert revoked_read.status_code == 401
    finally:
        await client.aclose()
        app.dependency_overrides.clear()
        await engine.dispose()

    # 5. LiveEncoderManager demand-gated start, MockCameraStreamSource push & idle SLOT_MEDIA_CODECS release
    clock = _FakeClock()
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    spawned: list[_FakeEncoderProc] = []

    def _make_streamer(**kwargs: Any) -> LiveNVENCStreamer:
        def _spawn(cmd: list[str]) -> _FakeEncoderProc:
            proc = _FakeEncoderProc(cmd)
            spawned.append(proc)
            return proc

        return LiveNVENCStreamer(**kwargs, process_factory=_spawn, encoder_override="h264_nvenc")

    manager = LiveEncoderManager(
        vram_ledger=ledger,
        publish_secret=publish_secret,
        idle_stop_s=20.0,
        vram_budget_mb_per_camera=48,
        streamer_factory=_make_streamer,
        clock=clock,
        capability=NVENCCapability(available=True, encoder_name="h264_nvenc", is_jetson=False),
    )

    # Zero demand -> zero encoders, zero SLOT_MEDIA_CODECS allocation
    assert manager.ensure_streaming(camera.id, 64, 48, 15, has_demand=False) is None
    assert spawned == []
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0

    # Active demand -> push frames from MockCameraStreamSource -> reserves SLOT_MEDIA_CODECS
    source_frames = make_deterministic_bgr_frames(count=2, width=64, height=48)
    with MockCameraStreamSource(source_frames, fps=15.0) as cam_src:
        for cap in cam_src.iter_frames():
            bgr = cap.ensure_cpu_bgr()
            ok = manager.push_frame(
                camera.id,
                bgr.tobytes(),
                width=64,
                height=48,
                fps=15,
                seq=cap.seq,
                monotonic_pts_ns=cap.monotonic_pts_ns,
                has_demand=True,
            )
            assert ok is True

    assert len(spawned) == 1
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 48
    assert manager.status()["active_cameras"] == [camera.id]

    # Demand drops past idle_stop_s -> encoder torn down & SLOT_MEDIA_CODECS released to 0
    clock.advance(25.0)
    assert manager.ensure_streaming(camera.id, 64, 48, 15, has_demand=False) is None
    assert spawned[0].terminated is True
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
    assert manager.status()["active_cameras"] == []
