"""Encryption helpers shared by notification APIs and the delivery worker."""

from __future__ import annotations

import logging

from sentinel.utils.security import decrypt_value, encrypt_value, get_device_key

logger = logging.getLogger("sentinel.notifications.preferences")

SECRET_KEYS = {
    "smtp_password",
    "bot_token",
    "auth_token",
    "account_sid",
    "webhook_url",
}


def encrypt_preferences(preferences: dict) -> dict:
    key = get_device_key()
    encrypted: dict = {}
    for channel, config in preferences.items():
        if not isinstance(config, dict):
            encrypted[channel] = config
            continue
        encrypted[channel] = {
            field: (
                encrypt_value(value, key)
                if field in SECRET_KEYS
                and value
                and isinstance(value, str)
                and not value.startswith("gAAAAA")
                else value
            )
            for field, value in config.items()
        }
    return encrypted


def decrypt_preferences(preferences: dict) -> dict:
    """Decrypt settings, disabling a channel whose secret cannot be recovered."""
    key = get_device_key()
    decrypted: dict = {}
    for channel, config in preferences.items():
        if not isinstance(config, dict):
            decrypted[channel] = config
            continue
        channel_config = dict(config)
        valid = True
        for field, value in config.items():
            if (
                field in SECRET_KEYS
                and value
                and isinstance(value, str)
                and value.startswith("gAAAAA")
            ):
                try:
                    channel_config[field] = decrypt_value(value, key)
                except Exception:
                    valid = False
                    channel_config[field] = None
                    logger.error(
                        "Could not decrypt %s credentials for channel %s",
                        field,
                        channel,
                    )
        if not valid:
            channel_config["enabled"] = False
        decrypted[channel] = channel_config
    return decrypted
