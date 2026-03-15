"""License validation — hardware-bound license keys with feature gating.

License keys are HMAC-signed JSON payloads containing:
- customer_name, device_id, expiry_date, max_cameras, features_enabled

The system checks the license on startup. If expired:
- 7-day grace period: full operation with banner warning
- After grace: cameras still record, but notifications are disabled
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import platform
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("sentinel.license")

LICENSE_PATH = Path("/opt/sentinel/config/license.key")
# In production, this would be an RSA public key. Using HMAC for simplicity.
_LICENSE_SECRET = b"sentinel-license-signing-key-v1"
GRACE_PERIOD_DAYS = 7


def get_device_id() -> str:
    """Generate a unique device ID from hardware identifiers."""
    try:
        with open("/etc/machine-id") as f:
            machine_id = f.read().strip()
    except FileNotFoundError:
        machine_id = str(uuid.getnode())

    raw = f"{machine_id}:{platform.node()}".encode()
    return hashlib.sha256(raw).hexdigest()[:16].upper()


@dataclass
class LicenseInfo:
    """Parsed and validated license information."""

    valid: bool
    customer_name: str
    device_id: str
    expiry_date: str
    max_cameras: int
    features: list[str]
    days_until_expiry: int
    expired: bool
    in_grace_period: bool
    notifications_enabled: bool
    message: str


def generate_license(
    customer_name: str,
    device_id: str,
    expiry_date: str,
    max_cameras: int = 4,
    features: list[str] | None = None,
) -> str:
    """Generate a signed license key.

    Args:
        customer_name: Customer/business name.
        device_id: Target device ID (from get_device_id()).
        expiry_date: Expiry date as YYYY-MM-DD.
        max_cameras: Maximum number of cameras allowed.
        features: List of enabled features. None = all features.

    Returns:
        Base64-encoded signed license string.
    """
    if features is None:
        features = [
            "detection", "alerts", "people_counting", "parking",
            "notifications", "analytics", "zones",
        ]

    payload = {
        "customer_name": customer_name,
        "device_id": device_id,
        "expiry_date": expiry_date,
        "max_cameras": max_cameras,
        "features": features,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }

    payload_json = json.dumps(payload, sort_keys=True)
    signature = hmac.new(_LICENSE_SECRET, payload_json.encode(), hashlib.sha256).hexdigest()

    import base64
    license_data = {"payload": payload, "signature": signature}
    return base64.b64encode(json.dumps(license_data).encode()).decode()


def validate_license(license_path: Path | None = None) -> LicenseInfo:
    """Validate the installed license.

    Returns LicenseInfo with validation results.
    """
    if license_path is None:
        license_path = LICENSE_PATH

    # No license file = unlicensed (full features, no restrictions for development)
    if not license_path.exists():
        return LicenseInfo(
            valid=True,
            customer_name="Development",
            device_id=get_device_id(),
            expiry_date="none",
            max_cameras=99,
            features=["all"],
            days_until_expiry=999,
            expired=False,
            in_grace_period=False,
            notifications_enabled=True,
            message="No license file — running in development mode",
        )

    try:
        import base64
        raw = license_path.read_text().strip()
        license_data = json.loads(base64.b64decode(raw))
        payload = license_data["payload"]
        signature = license_data["signature"]

        # Verify signature
        payload_json = json.dumps(payload, sort_keys=True)
        expected_sig = hmac.new(_LICENSE_SECRET, payload_json.encode(), hashlib.sha256).hexdigest()

        if not hmac.compare_digest(signature, expected_sig):
            return LicenseInfo(
                valid=False, customer_name="Unknown", device_id=get_device_id(),
                expiry_date="", max_cameras=0, features=[], days_until_expiry=0,
                expired=True, in_grace_period=False, notifications_enabled=False,
                message="Invalid license signature",
            )

        # Verify device ID
        current_device = get_device_id()
        if payload["device_id"] != current_device:
            return LicenseInfo(
                valid=False, customer_name=payload["customer_name"],
                device_id=current_device, expiry_date=payload["expiry_date"],
                max_cameras=0, features=[], days_until_expiry=0,
                expired=True, in_grace_period=False, notifications_enabled=False,
                message=f"License is for device {payload['device_id']}, this device is {current_device}",
            )

        # Check expiry
        expiry = datetime.strptime(payload["expiry_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        days_until = (expiry - now).days

        expired = days_until < 0
        in_grace = expired and abs(days_until) <= GRACE_PERIOD_DAYS
        notifications_ok = not expired or in_grace

        if expired and not in_grace:
            message = f"License expired {abs(days_until)} days ago — notifications disabled"
        elif in_grace:
            message = f"License expired — {GRACE_PERIOD_DAYS - abs(days_until)} days of grace remaining"
        elif days_until <= 30:
            message = f"License expires in {days_until} days"
        else:
            message = "License valid"

        return LicenseInfo(
            valid=True,
            customer_name=payload["customer_name"],
            device_id=current_device,
            expiry_date=payload["expiry_date"],
            max_cameras=payload["max_cameras"],
            features=payload["features"],
            days_until_expiry=days_until,
            expired=expired,
            in_grace_period=in_grace,
            notifications_enabled=notifications_ok,
            message=message,
        )

    except Exception as e:
        logger.error(f"License validation error: {e}")
        return LicenseInfo(
            valid=False, customer_name="Unknown", device_id=get_device_id(),
            expiry_date="", max_cameras=0, features=[], days_until_expiry=0,
            expired=True, in_grace_period=False, notifications_enabled=False,
            message=f"License read error: {e}",
        )
