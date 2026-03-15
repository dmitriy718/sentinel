"""Tests for license generation and validation."""

import base64
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

from sentinel.license import (
    generate_license,
    get_device_id,
    validate_license,
    GRACE_PERIOD_DAYS,
)


def test_get_device_id_is_stable():
    id1 = get_device_id()
    id2 = get_device_id()
    assert id1 == id2
    assert len(id1) == 16


def test_generate_license_produces_valid_base64():
    key = generate_license(
        customer_name="Test Corp",
        device_id=get_device_id(),
        expiry_date="2030-01-01",
    )
    decoded = base64.b64decode(key)
    data = json.loads(decoded)
    assert "payload" in data
    assert "signature" in data
    assert data["payload"]["customer_name"] == "Test Corp"


def test_validate_no_license_file():
    """No license file = development mode (unrestricted)."""
    info = validate_license(Path("/nonexistent/license.key"))
    assert info.valid is True
    assert info.customer_name == "Development"
    assert info.notifications_enabled is True
    assert info.max_cameras == 99


def test_validate_valid_license(tmp_path: Path):
    device_id = get_device_id()
    future = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%d")

    key = generate_license(
        customer_name="Valid Corp",
        device_id=device_id,
        expiry_date=future,
        max_cameras=2,
    )

    license_file = tmp_path / "license.key"
    license_file.write_text(key)

    info = validate_license(license_file)
    assert info.valid is True
    assert info.customer_name == "Valid Corp"
    assert info.expired is False
    assert info.notifications_enabled is True
    assert info.max_cameras == 2


def test_validate_expired_in_grace(tmp_path: Path):
    """License expired within grace period — notifications still work."""
    device_id = get_device_id()
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

    key = generate_license(
        customer_name="Grace Corp",
        device_id=device_id,
        expiry_date=yesterday,
    )

    license_file = tmp_path / "license.key"
    license_file.write_text(key)

    info = validate_license(license_file)
    assert info.valid is True
    assert info.expired is True
    assert info.in_grace_period is True
    assert info.notifications_enabled is True


def test_validate_expired_past_grace(tmp_path: Path):
    """License expired past grace period — notifications disabled."""
    device_id = get_device_id()
    old = (datetime.now(timezone.utc) - timedelta(days=GRACE_PERIOD_DAYS + 5)).strftime("%Y-%m-%d")

    key = generate_license(
        customer_name="Expired Corp",
        device_id=device_id,
        expiry_date=old,
    )

    license_file = tmp_path / "license.key"
    license_file.write_text(key)

    info = validate_license(license_file)
    assert info.valid is True
    assert info.expired is True
    assert info.in_grace_period is False
    assert info.notifications_enabled is False


def test_validate_wrong_device(tmp_path: Path):
    """License for different device is invalid."""
    future = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%d")

    key = generate_license(
        customer_name="Wrong Device",
        device_id="AAAA1111BBBB2222",  # wrong device
        expiry_date=future,
    )

    license_file = tmp_path / "license.key"
    license_file.write_text(key)

    info = validate_license(license_file)
    assert info.valid is False
    assert "device" in info.message.lower()


def test_validate_tampered_license(tmp_path: Path):
    """Tampered license signature is rejected."""
    device_id = get_device_id()
    future = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%d")

    key = generate_license("Tamper Corp", device_id, future)

    # Tamper with the payload
    decoded = json.loads(base64.b64decode(key))
    decoded["payload"]["max_cameras"] = 999
    tampered = base64.b64encode(json.dumps(decoded).encode()).decode()

    license_file = tmp_path / "license.key"
    license_file.write_text(tampered)

    info = validate_license(license_file)
    assert info.valid is False
    assert "signature" in info.message.lower()
