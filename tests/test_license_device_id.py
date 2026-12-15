"""Device identity for licensing must be per host, not a value shared by every install."""

import hashlib

from sentinel.license import get_device_id


def test_device_id_from_mounted_host_machine_id(tmp_path, monkeypatch):
    monkeypatch.delenv("SENTINEL_DEVICE_ID", raising=False)
    mid = tmp_path / "machine-id"
    mid.write_text("0123456789abcdef0123456789abcdef\n")
    monkeypatch.setenv("SENTINEL_HOST_MACHINE_ID_FILE", str(mid))
    expected = hashlib.sha256(b"sentinel-device:0123456789abcdef0123456789abcdef").hexdigest()[:16].upper()
    assert get_device_id() == expected
    mid.write_text("ffffffffffffffffffffffffffffffff\n")
    assert get_device_id() != expected  # different host, different device


def test_explicit_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("SENTINEL_DEVICE_ID", "abc123")
    monkeypatch.setenv("SENTINEL_HOST_MACHINE_ID_FILE", str(tmp_path / "missing"))
    assert get_device_id() == "ABC123"


def test_compose_does_not_ship_a_shared_device_id():
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text()
    assert "SENTINEL_DEVICE_ID:" not in compose
    assert "/etc/machine-id:/host/machine-id:ro" in compose
