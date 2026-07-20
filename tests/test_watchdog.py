"""Tests for watchdog — health checks, recovery, monitoring."""

import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from sentinel.watchdog.health import (
    SystemHealth,
    check_disk_space,
    check_memory_pressure,
    check_thermal_throttle,
    get_system_health,
)
from sentinel.watchdog.monitor import ProcessMonitor
from sentinel.watchdog.recovery import (
    BackupValidationError,
    cleanup_old_clips,
    create_backup,
    restore_backup,
    verify_backup,
)
from sentinel.watchdog.runner import MemoryRestartGate


# Health check tests

def test_get_system_health():
    health = get_system_health("/tmp")
    assert isinstance(health, SystemHealth)
    assert health.cpu_percent >= 0
    assert health.memory_total_mb > 0
    assert health.disk_total_gb > 0
    assert health.uptime_seconds > 0


def test_thermal_throttle_ok():
    assert check_thermal_throttle(50.0) is None


def test_thermal_throttle_reduce():
    assert check_thermal_throttle(82.0) == "reduce"


def test_thermal_throttle_throttle():
    assert check_thermal_throttle(87.0) == "throttle"


def test_thermal_throttle_pause():
    assert check_thermal_throttle(92.0) == "pause"


def test_thermal_throttle_none():
    assert check_thermal_throttle(None) is None


def test_disk_space_ok():
    assert check_disk_space(50.0) is None


def test_disk_space_warn():
    assert check_disk_space(85.0) == "warn"


def test_disk_space_cleanup():
    assert check_disk_space(92.0) == "cleanup"


def test_disk_space_critical():
    assert check_disk_space(96.0) == "critical"


def test_memory_ok():
    assert check_memory_pressure(70.0) is None


def test_memory_restart():
    assert check_memory_pressure(92.0) == "restart_inference"


def test_memory_restart_gate_avoids_restart_storm():
    gate = MemoryRestartGate(rearm_percent=85.0)

    assert gate.should_request(92.0) is True
    assert gate.should_request(96.0) is False
    assert gate.should_request(86.0) is False
    assert gate.should_request(85.0) is False
    assert gate.should_request(92.0) is True


# Process monitor tests

def test_monitor_safe_mode_after_max_restarts():
    monitor = ProcessMonitor(max_restarts=2, reset_window_s=60.0, backoff_delays=(0.0,))
    # Simulate restart recordings
    monitor._restart_counts["test-service"] = [time.monotonic(), time.monotonic()]
    with patch.object(monitor, "is_service_active", return_value=False):
        result = monitor.check_and_restart("test-service")
    # Service isn't actually running, so it'll try to check and find it's down
    # With 2 restarts already recorded, it should enter safe mode
    assert result == "safe_mode"
    assert monitor.safe_mode is True


# Recovery tests

def test_cleanup_old_clips():
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create some "old" files
        old_file = Path(tmpdir) / "old_clip.mp4"
        old_file.write_bytes(b"fake video data")
        # Set modification time to 60 days ago
        old_time = time.time() - (60 * 86400)
        os.utime(old_file, (old_time, old_time))

        # Create a "recent" file
        new_file = Path(tmpdir) / "new_clip.mp4"
        new_file.write_bytes(b"recent video")

        deleted = cleanup_old_clips(tmpdir, retention_days=30)

        assert deleted == 1
        assert not old_file.exists()
        assert new_file.exists()


def test_cleanup_preserves_recent():
    with tempfile.TemporaryDirectory() as tmpdir:
        recent = Path(tmpdir) / "recent.mp4"
        recent.write_bytes(b"data")

        deleted = cleanup_old_clips(tmpdir, retention_days=30)
        assert deleted == 0
        assert recent.exists()


def test_create_backup():
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a fake database file
        analytics_dir = Path(tmpdir) / "analytics"
        analytics_dir.mkdir()
        db_file = analytics_dir / "sentinel.db"
        db_file.write_bytes(b"fake db")

        result = create_backup(tmpdir, max_backups=3)

        assert result is not None
        backup_path = Path(result)
        assert (backup_path / "sentinel.db").exists()


def test_create_backup_prunes_old():
    with tempfile.TemporaryDirectory() as tmpdir:
        backup_dir = Path(tmpdir) / "backups"

        # Create 5 old backups
        for i in range(5):
            old_dir = backup_dir / f"2026-01-{i+1:02d}"
            old_dir.mkdir(parents=True)
            (old_dir / "sentinel.db").write_bytes(b"old")

        analytics_dir = Path(tmpdir) / "analytics"
        analytics_dir.mkdir()
        (analytics_dir / "sentinel.db").write_bytes(b"current")

        create_backup(tmpdir, max_backups=3)

        remaining = list(backup_dir.iterdir())
        assert len(remaining) <= 3


def test_backup_verification_and_restore_include_local_keys(tmp_path):
    import sqlite3

    analytics_dir = tmp_path / "analytics"
    analytics_dir.mkdir()
    database = analytics_dir / "sentinel.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    connection.execute(
        "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)"
    )
    connection.execute(
        "INSERT INTO users(id, email) VALUES (1, 'admin@sentinel.com')"
    )
    connection.execute("INSERT INTO schema_migrations(version) VALUES ('009')")
    connection.commit()
    connection.close()

    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    encryption_key = secrets_dir / "encryption.key"
    encryption_key.write_text("original-key", encoding="utf-8")

    backup_result = create_backup(str(tmp_path))
    assert backup_result is not None
    backup_path = Path(backup_result)
    manifest = verify_backup(backup_path)
    assert "sentinel.db" in manifest["files"]
    assert "secrets/encryption.key" in manifest["files"]

    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM users")
    connection.commit()
    connection.close()
    encryption_key.write_text("changed-key", encoding="utf-8")

    restored = restore_backup(backup_path, tmp_path)

    connection = sqlite3.connect(database)
    assert connection.execute("SELECT email FROM users").fetchone()[0] == (
        "admin@sentinel.com"
    )
    connection.close()
    assert encryption_key.read_text(encoding="utf-8") == "original-key"
    assert restored["restored_files"] == 2
    assert Path(restored["pre_restore_database"]).is_file()


def test_verify_backup_rejects_tampering(tmp_path):
    import sqlite3

    analytics_dir = tmp_path / "analytics"
    analytics_dir.mkdir()
    database = analytics_dir / "sentinel.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    connection.execute(
        "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)"
    )
    connection.commit()
    connection.close()

    backup_result = create_backup(str(tmp_path))
    assert backup_result is not None
    backup_database = Path(backup_result) / "sentinel.db"
    with backup_database.open("ab") as stream:
        stream.write(b"tampered")

    with pytest.raises(BackupValidationError, match="checksum mismatch"):
        verify_backup(Path(backup_result))
