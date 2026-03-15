"""License validation — hardware-bound license keys with Ed25519 signatures.

License keys are Ed25519-signed JSON payloads containing:
- customer_name, device_id, expiry_date, max_cameras, features_enabled

The PRIVATE key is kept only on the admin/licensing machine.
The PUBLIC key is embedded in the shipped product for verification only.
Customers cannot forge licenses because they don't have the private key.

The system checks the license on startup. If expired:
- 7-day grace period: full operation with banner warning
- After grace: cameras still record, but notifications are disabled
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import platform
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives import serialization

logger = logging.getLogger("sentinel.license")

LICENSE_PATH = Path("/opt/sentinel/config/license.key")
KEYS_DIR = Path("/opt/sentinel/config/keys")
GRACE_PERIOD_DAYS = 7


def _load_public_key() -> Ed25519PublicKey | None:
    """Load the embedded public key for license verification."""
    pub_path = KEYS_DIR / "license_verify.pub"
    if pub_path.exists():
        return serialization.load_pem_public_key(pub_path.read_bytes())
    return None


def _load_private_key() -> Ed25519PrivateKey | None:
    """Load the private key for license generation (admin machine only)."""
    priv_path = KEYS_DIR / "license_sign.key"
    if priv_path.exists():
        return serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    return None


def generate_keypair(output_dir: str | None = None) -> tuple[str, str]:
    """Generate a new Ed25519 keypair for license signing.

    Run this ONCE on your admin machine:
        python -c "from sentinel.license import generate_keypair; generate_keypair('/path/to/keys')"

    Then copy the .pub file to each Jetson at /opt/sentinel/config/keys/license_verify.pub
    Keep the .key file SECRET on your admin machine only.

    Returns (private_key_path, public_key_path).
    """
    if output_dir is None:
        output_dir = str(KEYS_DIR)

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_path = out / "license_sign.key"
    pub_path = out / "license_verify.pub"

    priv_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    priv_path.chmod(0o600)

    pub_path.write_bytes(
        public_key.public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    logger.info(f"Keypair generated: {priv_path} (KEEP SECRET), {pub_path} (deploy to devices)")
    return str(priv_path), str(pub_path)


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
    private_key: Ed25519PrivateKey | None = None,
) -> str:
    """Generate a signed license key.

    Args:
        customer_name: Customer/business name.
        device_id: Target device ID (from get_device_id()).
        expiry_date: Expiry date as YYYY-MM-DD.
        max_cameras: Maximum number of cameras allowed.
        features: List of enabled features. None = all features.
        private_key: Ed25519 private key. If None, loads from KEYS_DIR.

    Returns:
        Base64-encoded signed license string.
    """
    if features is None:
        features = [
            "detection", "alerts", "people_counting", "parking",
            "notifications", "analytics", "zones",
        ]

    if private_key is None:
        private_key = _load_private_key()
        if private_key is None:
            raise RuntimeError(
                "No private key found. Generate a keypair first:\n"
                "  python -c \"from sentinel.license import generate_keypair; generate_keypair()\""
            )

    payload = {
        "customer_name": customer_name,
        "device_id": device_id,
        "expiry_date": expiry_date,
        "max_cameras": max_cameras,
        "features": features,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }

    payload_json = json.dumps(payload, sort_keys=True)
    signature = private_key.sign(payload_json.encode())

    license_data = {
        "payload": payload,
        "signature": base64.b64encode(signature).decode(),
    }
    return base64.b64encode(json.dumps(license_data).encode()).decode()


def validate_license(license_path: Path | None = None) -> LicenseInfo:
    """Validate the installed license."""
    if license_path is None:
        license_path = LICENSE_PATH

    if not license_path.exists():
        return LicenseInfo(
            valid=True, customer_name="Development", device_id=get_device_id(),
            expiry_date="none", max_cameras=99, features=["all"],
            days_until_expiry=999, expired=False, in_grace_period=False,
            notifications_enabled=True,
            message="No license file — running in development mode",
        )

    public_key = _load_public_key()
    if public_key is None:
        return LicenseInfo(
            valid=True, customer_name="Development", device_id=get_device_id(),
            expiry_date="none", max_cameras=99, features=["all"],
            days_until_expiry=999, expired=False, in_grace_period=False,
            notifications_enabled=True,
            message="No public key installed — running in development mode",
        )

    try:
        raw = license_path.read_text().strip()
        license_data = json.loads(base64.b64decode(raw))
        payload = license_data["payload"]
        signature = base64.b64decode(license_data["signature"])

        # Verify Ed25519 signature
        payload_json = json.dumps(payload, sort_keys=True)
        try:
            public_key.verify(signature, payload_json.encode())
        except Exception:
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
            valid=True, customer_name=payload["customer_name"],
            device_id=current_device, expiry_date=payload["expiry_date"],
            max_cameras=payload["max_cameras"], features=payload["features"],
            days_until_expiry=days_until, expired=expired,
            in_grace_period=in_grace, notifications_enabled=notifications_ok,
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
