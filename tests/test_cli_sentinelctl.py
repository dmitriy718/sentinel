"""Unit and integration tests for Unified CLI (sentinelctl) and restore_backup.py (Rank 38)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import socket
import threading

from sentinel.capabilities import capability_manifest
from sentinel.cli import sentinelctl
from sentinel.cli.sentinelctl import main
from sentinel.config import load_config
from sentinel.migrations.runner import run_migrations
from sentinel.models.base import Base, get_engine
from sentinel.version import __version__
from sentinel.watchdog.recovery import create_backup


def _start_tcp_responder(response_bytes: bytes, *, redis_mode: bool = False):
    """Spin up a local ephemeral TCP server on 127.0.0.1 for bounded protocol tests."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    received: list[bytes] = []
    stop_event = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.5)
        while not stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(1.0)
                if redis_mode:
                    while not stop_event.is_set():
                        try:
                            data = conn.recv(4096)
                        except (socket.timeout, OSError):
                            break
                        if not data:
                            break
                        received.append(data)
                        upper = data.upper()
                        # Respond per RESP command pipelined or sent singly
                        replies = []
                        for cmd_chunk in upper.split(b"*")[1:]:
                            if b"\r\nPING\r\n" in cmd_chunk:
                                replies.append(b"+PONG\r\n")
                            else:
                                replies.append(b"+OK\r\n")
                        conn.sendall(b"".join(replies) if replies else b"+PONG\r\n")
                else:
                    try:
                        data = conn.recv(4096)
                        if data:
                            received.append(data)
                    except OSError:
                        pass
                    if response_bytes:
                        try:
                            conn.sendall(response_bytes)
                        except OSError:
                            pass

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    return srv, port, received, stop_event, thread


def _stop_tcp_responder(srv, stop_event, thread) -> None:
    stop_event.set()
    try:
        srv.close()
    except OSError:
        pass
    thread.join(timeout=2.0)


def _create_migrated_sqlite_db(db_path: Path) -> str:
    """Create a real SQLite DB with full Sentinel schema and applied migrations."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    async def _init() -> None:
        engine = get_engine(db_url)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await run_migrations(engine)
        finally:
            await engine.dispose()

    asyncio.run(_init())
    return db_url


def test_sentinelctl_version_truthful_text_and_json(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(tmp_path / "missing.yaml"))

    ret = main(["version"])
    assert ret == 0
    text_out = capsys.readouterr().out
    assert f"Sentinel AI Platform: v{__version__}" in text_out
    assert "[✓]" not in text_out
    assert "NVIDIA DeepStream Zero-Copy NVMM Pipeline" not in text_out
    assert "TPM 2.0 / Hardware Fuse Signing" not in text_out
    assert "Decentralized Sentinel Mesh (Quorum-Fenced" not in text_out
    assert "custody_assurance=" in text_out
    assert any(
        badge in text_out
        for badge in ("[READY]", "[UNPROVISIONED]", "[EXPERIMENTAL]", "[CONTRACT_ONLY]")
    )

    ret_json = main(["version", "--json"])
    assert ret_json == 0
    payload = json.loads(capsys.readouterr().out)
    expected_manifest = capability_manifest(load_config())

    assert payload["version"] == __version__
    assert payload["model"] == expected_manifest["model"]
    assert payload["precision"] == expected_manifest["precision"]
    assert payload["model_ready"] == expected_manifest["model_ready"]
    assert payload["hardware_acceleration"] == expected_manifest["hardware_acceleration"]
    assert payload["key_vault"]["available"] is True
    assert payload["key_vault"]["custody_assurance"] in {
        "hardware_tpm2",
        "external_secret_kms",
        "host_bound_only",
    }

    live_by_key = {c["key"]: c for c in expected_manifest["capabilities"]}
    cli_by_key = {c["key"]: c for c in payload["capabilities"]}
    assert set(cli_by_key) == set(live_by_key)
    for key, cap in cli_by_key.items():
        assert cap["ready"] is live_by_key[key]["ready"]
        assert cap["badge"] in {"READY", "UNPROVISIONED", "EXPERIMENTAL", "CONTRACT_ONLY"}
        if cap["ready"]:
            assert cap["badge"] == "READY"
        else:
            assert cap["badge"] != "READY"
    assert cli_by_key["plugins"]["badge"] == "CONTRACT_ONLY"
    assert cli_by_key["mesh"]["badge"] == "CONTRACT_ONLY"
    assert cli_by_key["multi_modal_sensors"]["badge"] == "EXPERIMENTAL"


def test_sentinelctl_benchmark_honest_preprocess_label(capsys, tmp_path):
    ret = main(["benchmark", "--frames", "5"])
    assert ret == 0
    out = capsys.readouterr().out
    assert "Preprocess Resize Microbenchmark" in out
    assert "no neural model executed" in out
    assert "Edge Inference Benchmark" not in out
    assert "Benchmark Results" in out
    assert "FPS" in out
    assert "Mean Latency" in out

    ret_json = main(["benchmark", "--frames", "5", "--json"])
    assert ret_json == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["benchmark_type"] == "Preprocess Resize Microbenchmark"
    assert data["neural_model_executed"] is False

    # Passing a nonexistent --model must fail honestly (exit 1)
    ret_missing = main(["benchmark", "--frames", "2", "--model", str(tmp_path / "missing.onnx"), "--json"])
    assert ret_missing == 1
    err_data = json.loads(capsys.readouterr().out)
    assert err_data["ok"] is False
    assert err_data["neural_model_executed"] is False


def test_sentinelctl_camera_probe_unreachable_and_missing_file_fail(capsys, tmp_path):
    # Closed port on loopback must return exit code 1 (never synthetic REACHABLE!)
    ret_rtsp = main([
        "camera",
        "probe",
        "--uri",
        "rtsp://camuser:SuperSecretPass99@127.0.0.1:1/live",
        "--timeout",
        "0.5",
        "--json",
    ])
    assert ret_rtsp == 1
    raw_out = capsys.readouterr().out
    assert "SuperSecretPass99" not in raw_out
    assert "camuser" not in raw_out
    data = json.loads(raw_out)
    assert data["reachable"] is False
    assert "SuperSecretPass99" not in data["uri"]

    # Missing local file must also return exit code 1
    missing = tmp_path / "does_not_exist.mp4"
    ret_missing = main(["camera", "probe", "--uri", str(missing), "--json"])
    assert ret_missing == 1
    missing_data = json.loads(capsys.readouterr().out)
    assert missing_data["reachable"] is False
    assert missing_data["readable"] is False


def test_sentinelctl_camera_probe_real_rtsp_and_local_file_succeed(capsys, tmp_path):
    rtsp_reply = b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nPublic: OPTIONS, DESCRIBE, SETUP, PLAY\r\n\r\n"
    srv, port, received, stop_event, thread = _start_tcp_responder(rtsp_reply)
    try:
        ret = main([
            "camera",
            "probe",
            "--uri",
            f"rtsp://admin:TopSecret42!@127.0.0.1:{port}/stream1",
            "--timeout",
            "2.0",
            "--json",
        ])
    finally:
        _stop_tcp_responder(srv, stop_event, thread)

    assert ret == 0
    raw_out = capsys.readouterr().out
    assert "TopSecret42!" not in raw_out
    assert "admin:" not in raw_out
    data = json.loads(raw_out)
    assert data["reachable"] is True
    assert data["rtsp_status_code"] == 200
    assert data["port"] == port
    assert received and received[0].startswith(b"OPTIONS rtsp://127.0.0.1:")
    assert b"TopSecret42!" not in received[0]

    # Existing readable local file succeeds
    sample = tmp_path / "clip.mp4"
    sample.write_bytes(b"ftypmp42test")
    ret_file = main(["camera", "probe", "--uri", str(sample), "--json"])
    assert ret_file == 0
    file_data = json.loads(capsys.readouterr().out)
    assert file_data["reachable"] is True
    assert file_data["size_bytes"] == len(b"ftypmp42test")


def test_sentinelctl_doctor_fails_on_unhealthy_deps_and_passes_when_healthy(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    monkeypatch.setenv("SENTINEL_SECRET_DIR", str(tmp_path / "secrets"))

    # 1. Unhealthy path: unmigrated DB, unreachable Redis, unprovisioned models -> exit 1
    bad_db = tmp_path / "unmigrated.db"
    bad_db.write_bytes(b"")
    bad_cfg = tmp_path / "bad_sentinel.yaml"
    bad_cfg.write_text(
        f"""
environment: test
database:
  url: sqlite+aiosqlite:///{bad_db.as_posix()}
redis:
  url: redis://127.0.0.1:1/0
storage:
  data_dir: {tmp_path.as_posix()}
  models_dir: {(tmp_path / "empty_models").as_posix()}
faces:
  enabled: false
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(bad_cfg))
    monkeypatch.delenv("SENTINEL_DATABASE_URL", raising=False)
    monkeypatch.delenv("SENTINEL_DB_PATH", raising=False)

    ret_fail = main(["doctor", "--json", "--redis-timeout", "0.3"])
    assert ret_fail == 1
    fail_payload = json.loads(capsys.readouterr().out)
    assert fail_payload["ok"] is False
    assert "database" in fail_payload["failed_critical"]
    assert "redis" in fail_payload["failed_critical"]
    assert "models" in fail_payload["failed_critical"]

    # Text output must NOT blindly claim DIAGNOSTICS PASSED
    ret_fail_text = main(["doctor", "--redis-timeout", "0.3"])
    assert ret_fail_text == 1
    fail_text = capsys.readouterr().out
    assert "DIAGNOSTICS FAILED" in fail_text
    assert "DIAGNOSTICS PASSED" not in fail_text

    # 2. Healthy path: migrated SQLite DB, live local mock Redis PONG responder, provisioned detector model
    good_db = tmp_path / "healthy.db"
    good_db_url = _create_migrated_sqlite_db(good_db)

    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    pt = models_dir / "yolo11s.pt"
    pt.write_bytes(b"stub-model-weights")
    pt.with_suffix(".pt.sha256").write_text("0" * 64, encoding="utf-8")
    pt.with_suffix(".pt.provenance.json").write_text("{}", encoding="utf-8")

    srv, redis_port, _rec, stop_event, thread = _start_tcp_responder(
        b"+PONG\r\n", redis_mode=True
    )
    try:
        good_cfg = tmp_path / "good_sentinel.yaml"
        good_cfg.write_text(
            f"""
environment: test
database:
  url: {good_db_url}
redis:
  url: redis://127.0.0.1:{redis_port}/0
storage:
  data_dir: {tmp_path.as_posix()}
  models_dir: {models_dir.as_posix()}
inference:
  model_name: yolo11s
  hardware_acceleration: auto
faces:
  enabled: false
""",
            encoding="utf-8",
        )
        monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(good_cfg))

        ret_ok = main(["doctor", "--json", "--redis-timeout", "1.0", "--min-disk-gb", "0.01"])
        assert ret_ok == 0
        ok_payload = json.loads(capsys.readouterr().out)
        assert ok_payload["ok"] is True
        assert ok_payload["failed_critical"] == []
        checks_by_name = {c["name"]: c for c in ok_payload["checks"]}
        assert checks_by_name["database"]["ok"] is True
        assert checks_by_name["redis"]["ok"] is True
        assert checks_by_name["models"]["ok"] is True
        assert checks_by_name["key_vault"]["ok"] is True
        assert checks_by_name["startup_config"]["ok"] is True
        assert checks_by_name["disk_memory"]["ok"] is True

        ret_ok_text = main(["doctor", "--redis-timeout", "1.0", "--min-disk-gb", "0.01"])
        assert ret_ok_text == 0
        assert "DIAGNOSTICS PASSED" in capsys.readouterr().out
    finally:
        _stop_tcp_responder(srv, stop_event, thread)


def test_restore_backup_script_dry_run_and_postconditions(capsys, tmp_path, monkeypatch):
    # Load scripts/restore_backup.py dynamically so it runs cleanly from any cwd
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "restore_backup.py"
    spec = importlib.util.spec_from_file_location("restore_backup_script", script_path)
    assert spec is not None and spec.loader is not None
    restore_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restore_mod)

    # Create a source Sentinel data dir with a real migrated DB + secrets and build a checksummed backup
    source_data = tmp_path / "source_data"
    source_db = source_data / "analytics" / "sentinel.db"
    _create_migrated_sqlite_db(source_db)
    (source_data / "secrets").mkdir(parents=True, exist_ok=True)
    (source_data / "secrets" / "jwt.key").write_text("dummy-test-key", encoding="utf-8")

    cfg_path = tmp_path / "sentinel.yaml"
    cfg_path.write_text("environment: test\n", encoding="utf-8")
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(cfg_path))

    backup_dir = create_backup(str(source_data))
    assert backup_dir is not None

    # Target data dir initially has a sentinel marker DB that dry-run MUST NOT touch
    target_data = tmp_path / "target_data"
    target_db = target_data / "analytics" / "sentinel.db"
    target_db.parent.mkdir(parents=True, exist_ok=True)
    target_db.write_bytes(b"pre-existing-untouched-marker")

    # 1. --dry-run must preview without modifying target DB
    ret_dry = restore_mod.main([
        str(backup_dir),
        "--data-dir",
        str(target_data),
        "--dry-run",
        "--execution-id",
        "exec-restore-dry-1",
        "--json",
    ])
    assert ret_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["status"] == "dry_run"
    assert dry_out["dry_run"] is True
    assert dry_out["execution_id"] == "exec-restore-dry-1"
    assert dry_out["verified"] is True
    assert dry_out["existing_database_present"] is True
    assert any(item["source"] == "sentinel.db" for item in dry_out["planned_restores"])
    assert target_db.read_bytes() == b"pre-existing-untouched-marker"

    # 2. Live --restore --confirm-services-stopped verifies PRAGMA integrity_check & migration postconditions
    # Replace the marker file with a valid pre-existing SQLite DB first (restore_backup backs up existing DB via SQLite backup API)
    target_db.unlink()
    _create_migrated_sqlite_db(target_db)
    ret_live = restore_mod.main([
        str(backup_dir),
        "--data-dir",
        str(target_data),
        "--restore",
        "--confirm-services-stopped",
        "--execution-id",
        "exec-restore-live-1",
        "--json",
    ])
    assert ret_live == 0
    live_out = json.loads(capsys.readouterr().out)
    assert live_out["status"] == "restored"
    assert live_out["dry_run"] is False
    assert live_out["execution_id"] == "exec-restore-live-1"
    assert live_out["postcondition_ok"] is True
    assert live_out["postconditions"]["sqlite_integrity_ok"] is True
    assert live_out["postconditions"]["sqlite_integrity_check"] == "ok"
    assert live_out["postconditions"]["migration_postconditions_ok"] is True
    assert (target_data / "secrets" / "jwt.key").read_text(encoding="utf-8") == "dummy-test-key"


def test_sentinelctl_help(capsys):
    ret = main([])
    assert ret == 0
    captured = capsys.readouterr()
    assert "usage:" in captured.out or "sentinelctl" in captured.out
    assert sentinelctl.build_parser().prog == "sentinelctl"


def test_sentinelctl_vault_subcommands_status_dry_run_and_verify_recovery(
    capsys, tmp_path, monkeypatch
):
    import secrets
    import shutil

    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "sentinelctl-vault-test-host")
    monkeypatch.setattr("sentinel.provenance.key_vault.probe_tpm2_capability", lambda: (False, False))

    vault_dir = tmp_path / "kv"
    ext_key = tmp_path / "ext_secrets" / "wrap.key"
    ext_key.parent.mkdir(parents=True, exist_ok=True)
    ext_key.write_bytes(secrets.token_bytes(32))

    # 1. vault status initializes/inspects cleanly
    rc_st = main(["vault", "status", "--key-dir", str(vault_dir), "--json"])
    assert rc_st == 0
    st = json.loads(capsys.readouterr().out)
    assert st["ok"] is True
    assert st["custody_assurance"] == "host_bound_only"

    # 2. vault rewrap --dry-run previews upgrade without mutating sealed state
    rc_dry = main([
        "vault",
        "rewrap",
        "--key-dir",
        str(vault_dir),
        "--new-wrap-key-file",
        str(ext_key),
        "--dry-run",
        "--execution-id",
        "exec-cli-vault-dry",
        "--json",
    ])
    assert rc_dry == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["status"] == "dry_run"
    assert dry["execution_id"] == "exec-cli-vault-dry"
    assert dry["would_rewrap"] is True
    assert dry["target_custody_assurance"] == "external_secret_kms"

    # 3. vault verify-recovery verifies a staged backup copy
    backup_dir = tmp_path / "kv_backup"
    shutil.copytree(vault_dir, backup_dir)
    rc_ver = main(["vault", "verify-recovery", "--backup-dir", str(backup_dir), "--json"])
    assert rc_ver == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["ok"] is True
    assert ver["sign_verify_self_test_ok"] is True


def test_sentinelctl_db_repair_and_cameras_repair_execution_id_audit_and_replay(
    capsys, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from sentinel.models.alert import Alert
    from sentinel.models.audit import AuditLog
    from sentinel.models.base import get_session
    from sentinel.models.camera import Camera
    from sentinel.models.incident import Incident
    from sentinel.models.tenant import Tenant

    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "cli_audit_replay.db"
    db_url = _create_migrated_sqlite_db(db_path)

    async def _seed_rows() -> None:
        engine = get_engine(db_url)
        try:
            async for session in get_session(engine):
                tenant = Tenant(id=1, name="AuditTenant", slug="audit-tenant")
                session.add(tenant)
                await session.flush()
                cam1 = Camera(
                    id=1,
                    tenant_id=tenant.id,
                    name="Cam-DB-Repair",
                    source_type="rtsp",
                    source_uri="rtsp://user:SecretDbRepair1@10.0.0.11/live",
                    source_fingerprint=None,
                )
                session.add(cam1)
                await session.flush()
                session.add(
                    Alert(
                        id=10,
                        tenant_id=tenant.id,
                        camera_id=cam1.id,
                        alert_type="intrusion",
                        severity="high",
                        confidence=0.9,
                        status="open",
                    )
                )
                session.add(
                    Incident(
                        id=20,
                        tenant_id=tenant.id,
                        title="Incident needing 006 backfill",
                        status="open",
                        severity="high",
                        alert_ids=[10],
                        camera_ids=[1],
                    )
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_seed_rows())

    # 1. db repair --dry-run includes execution_id and writes no AuditLog
    rc_db_dry = main([
        "db",
        "repair",
        "--database-url",
        db_url,
        "--dry-run",
        "--execution-id",
        "exec-db-dry-1",
        "--json",
    ])
    assert rc_db_dry == 0
    db_dry = json.loads(capsys.readouterr().out)
    assert db_dry["execution_id"] == "exec-db-dry-1"
    assert db_dry["audit_log_id"] is None
    assert db_dry["would_repair"] == 2

    # 2. Live db repair persists AuditLog-linked outcome
    rc_db_live = main([
        "db",
        "repair",
        "--database-url",
        db_url,
        "--execution-id",
        "exec-db-live-1",
        "--json",
    ])
    assert rc_db_live == 0
    raw_db_live = capsys.readouterr().out
    assert "SecretDbRepair1" not in raw_db_live
    db_live = json.loads(raw_db_live)
    assert db_live["execution_id"] == "exec-db-live-1"
    assert db_live["idempotent_replay"] is False
    assert isinstance(db_live["audit_log_id"], int)
    assert db_live["postcondition_ok"] is True
    assert db_live["repaired"] == 2

    # 3. Replaying db repair with identical --execution-id returns cached outcome without duplicate AuditLog
    rc_db_replay = main([
        "db",
        "repair",
        "--database-url",
        db_url,
        "--execution-id",
        "exec-db-live-1",
        "--json",
    ])
    assert rc_db_replay == 0
    db_replay = json.loads(capsys.readouterr().out)
    assert db_replay["idempotent_replay"] is True
    assert db_replay["audit_log_id"] == db_live["audit_log_id"]
    assert db_replay["execution_id"] == "exec-db-live-1"
    assert db_replay["repaired"] == 2

    # 4. Seed a new plaintext RTSP camera and run cameras verify-credentials --repair --execution-id
    async def _seed_cam2() -> None:
        engine = get_engine(db_url)
        try:
            async for session in get_session(engine):
                session.add(
                    Camera(
                        id=2,
                        tenant_id=1,
                        name="Cam-Cred-Repair",
                        source_type="rtsp",
                        source_uri="rtsp://admin:SecretCamRepair2@10.0.0.12/live",
                        source_fingerprint=None,
                    )
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_seed_cam2())

    rc_cam_live = main([
        "cameras",
        "verify-credentials",
        "--repair",
        "--database-url",
        db_url,
        "--execution-id",
        "exec-cam-repair-1",
        "--json",
    ])
    assert rc_cam_live == 0
    raw_cam_live = capsys.readouterr().out
    assert "SecretCamRepair2" not in raw_cam_live
    cam_live = json.loads(raw_cam_live)
    assert cam_live["ok"] is True
    assert cam_live["repaired"] == 1
    assert cam_live["execution_id"] == "exec-cam-repair-1"
    assert cam_live["idempotent_replay"] is False
    assert isinstance(cam_live["audit_log_id"], int)
    assert cam_live["postcondition_ok"] is True

    # 5. Replaying cameras verify-credentials --repair with same --execution-id returns cached outcome
    rc_cam_replay = main([
        "cameras",
        "verify-credentials",
        "--repair",
        "--database-url",
        db_url,
        "--execution-id",
        "exec-cam-repair-1",
        "--json",
    ])
    assert rc_cam_replay == 0
    cam_replay = json.loads(capsys.readouterr().out)
    assert cam_replay["idempotent_replay"] is True
    assert cam_replay["audit_log_id"] == cam_live["audit_log_id"]
    assert cam_replay["execution_id"] == "exec-cam-repair-1"
    assert cam_replay["repaired"] == 1

    # Verify exact AuditLog rows persisted in database (1 per execution_id, zero duplicates)
    async def _inspect_audits() -> list[AuditLog]:
        engine = get_engine(db_url)
        try:
            async for session in get_session(engine):
                return list(
                    (await session.execute(select(AuditLog).order_by(AuditLog.id.asc()))).scalars().all()
                )
        finally:
            await engine.dispose()
        return []

    audits = asyncio.run(_inspect_audits())
    assert len(audits) == 2
    assert audits[0].action == "cli.db.repair"
    assert audits[0].details["execution_id"] == "exec-db-live-1"
    assert audits[1].action == "cli.cameras.repair_credentials"
    assert audits[1].details["execution_id"] == "exec-cam-repair-1"
