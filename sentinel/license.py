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
import os
import platform
import re
import uuid
from binascii import Error as Base64Error
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives import serialization

logger = logging.getLogger("sentinel.license")

LICENSE_PATH = Path(
    os.getenv("SENTINEL_LICENSE_PATH", "/opt/sentinel/config/license.key")
)
KEYS_DIR = Path(
    os.getenv("SENTINEL_LICENSE_KEYS_DIR", "/opt/sentinel/config/keys")
)
GRACE_PERIOD_DAYS = 7
_FEATURE_RE = re.compile(r"^[a-z][a-z0-9_]{0,49}$")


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
    override = os.getenv("SENTINEL_DEVICE_ID")
    if override:
        return override.strip().upper()
    # Containers: the host's machine-id is mounted read-only. Container hostnames
    # change on every re-create, so the host id alone identifies the device.
    host_file = os.getenv("SENTINEL_HOST_MACHINE_ID_FILE")
    if host_file:
        try:
            host_id = Path(host_file).read_text(encoding="utf-8").strip()
        except OSError:
            host_id = ""
        if host_id:
            return hashlib.sha256(f"sentinel-device:{host_id}".encode()).hexdigest()[:16].upper()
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
    private_key: Ed25519PrivateKey | None = None,  # gitleaks:allow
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

    try:
        from sentinel.config import load_config

        development_mode = load_config().environment in {"development", "test"}
    except Exception:
        # Invalid configuration must never accidentally disable production
        # license enforcement.
        raw_env = os.getenv(
            "SENTINEL_ENVIRONMENT", os.getenv("SENTINEL_ENV", "production")
        ).lower()
        development_mode = raw_env in {"development", "test"}
    if not license_path.exists() and development_mode:
        return LicenseInfo(
            valid=True, customer_name="Development", device_id=get_device_id(),
            expiry_date="none", max_cameras=99, features=["all"],
            days_until_expiry=999, expired=False, in_grace_period=False,
            notifications_enabled=True,
            message="No license file — running in development mode",
        )
    if not license_path.exists():
        return _invalid_license("License is not installed")

    public_key = _load_public_key()
    if public_key is None and development_mode:
        return LicenseInfo(
            valid=True, customer_name="Development", device_id=get_device_id(),
            expiry_date="none", max_cameras=99, features=["all"],
            days_until_expiry=999, expired=False, in_grace_period=False,
            notifications_enabled=True,
            message="No public key installed — running in development mode",
        )
    if public_key is None:
        return _invalid_license("License verification key is not installed")

    try:
        raw = license_path.read_text(encoding="utf-8").strip()
        if len(raw) > 64_000:
            return _invalid_license("License file is invalid")
        license_data = json.loads(base64.b64decode(raw, validate=True))
        if (
            not isinstance(license_data, dict)
            or set(license_data) != {"payload", "signature"}
            or not isinstance(license_data["payload"], dict)
            or not isinstance(license_data["signature"], str)
        ):
            return _invalid_license("License file is invalid")
        payload = license_data["payload"]
        signature = base64.b64decode(license_data["signature"], validate=True)
        if len(signature) != 64:
            return _invalid_license("License signature is invalid")

        # Authenticate the complete payload before reporting semantic errors.
        # This avoids treating attacker-controlled fields as trusted input.
        payload_json = json.dumps(payload, sort_keys=True)
        try:
            public_key.verify(signature, payload_json.encode())
        except Exception:
            return _invalid_license("License signature is invalid")

        required_fields = {
            "customer_name",
            "device_id",
            "expiry_date",
            "max_cameras",
            "features",
            "issued_at",
        }
        if set(payload) != required_fields:
            return _invalid_license("License payload is invalid")
        customer_name = payload["customer_name"]
        licensed_device = payload["device_id"]
        expiry_date = payload["expiry_date"]
        max_cameras = payload["max_cameras"]
        features = payload["features"]
        if (
            not isinstance(customer_name, str)
            or not 1 <= len(customer_name.strip()) <= 200
            or not isinstance(licensed_device, str)
            or not re.fullmatch(r"[A-F0-9]{16}", licensed_device)
            or not isinstance(expiry_date, str)
            or not isinstance(max_cameras, int)
            or isinstance(max_cameras, bool)
            or not 1 <= max_cameras <= 256
            or not isinstance(features, list)
            or not 1 <= len(features) <= 64
            or not all(
                isinstance(feature, str) and _FEATURE_RE.fullmatch(feature)
                for feature in features
            )
            or len(set(features)) != len(features)
            or not isinstance(payload["issued_at"], str)
        ):
            return _invalid_license("License payload is invalid")

        # Verify device ID
        current_device = get_device_id()
        if licensed_device != current_device:
            return _invalid_license("License does not match this device")

        # Check expiry
        expiry = datetime.strptime(expiry_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        datetime.fromisoformat(payload["issued_at"].replace("Z", "+00:00"))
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
            valid=True, customer_name=customer_name.strip(),
            device_id=current_device, expiry_date=expiry_date,
            max_cameras=max_cameras, features=features,
            days_until_expiry=days_until, expired=expired,
            in_grace_period=in_grace, notifications_enabled=notifications_ok,
            message=message,
        )

    except (OSError, Base64Error, UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError, TypeError):
        logger.warning("License file could not be parsed")
        return _invalid_license("License could not be validated")


def _invalid_license(message: str) -> LicenseInfo:
    return LicenseInfo(
        valid=False,
        customer_name="Unknown",
        device_id=get_device_id(),
        expiry_date="",
        max_cameras=0,
        features=[],
        days_until_expiry=0,
        expired=True,
        in_grace_period=False,
        notifications_enabled=False,
        message=message,
    )


def feature_enabled(info: LicenseInfo, feature: str) -> bool:
    return info.valid and ("all" in info.features or feature in info.features)
