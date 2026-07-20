"""Outbound URL validation for cameras, webhooks, and integrations."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import SplitResult, urlsplit


class UnsafeURL(ValueError):
    """Raised when an outbound destination crosses a protected boundary."""


def _parse_url(url: str, schemes: set[str]) -> SplitResult:
    if len(url) > 2048 or any(ord(char) < 32 for char in url):
        raise UnsafeURL("URL is invalid or too long")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in schemes or not parsed.hostname:
        raise UnsafeURL(f"URL scheme must be one of: {', '.join(sorted(schemes))}")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise UnsafeURL("URL port is invalid") from exc
    return parsed


def _is_protected(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    )


def validate_rtsp_url(url: str) -> str:
    """Validate a camera URL while allowing normal private-LAN cameras."""
    parsed = _parse_url(url, {"rtsp", "rtsps"})
    hostname = parsed.hostname or ""
    if hostname.lower() == "localhost":
        raise UnsafeURL("Camera URL cannot target localhost")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and _is_protected(address):
        raise UnsafeURL("Camera URL cannot target loopback, link-local, or reserved hosts")
    return url


def validate_webhook_url_syntax(url: str) -> str:
    """Validate webhook syntax and reject obvious local destinations."""
    parsed = _parse_url(url, {"https", "http"})
    if parsed.username or parsed.password:
        raise UnsafeURL("Webhook URLs cannot contain credentials")
    hostname = (parsed.hostname or "").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise UnsafeURL("Webhook URL cannot target localhost")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and (address.is_private or _is_protected(address)):
        raise UnsafeURL("Webhook URL must use a public destination")
    return url


async def validate_public_webhook_destination(url: str) -> str:
    """Resolve every webhook address and reject private/protected networks."""
    parsed = _parse_url(validate_webhook_url_syntax(url), {"https", "http"})
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        records = await loop.getaddrinfo(
            parsed.hostname,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeURL("Webhook hostname could not be resolved") from exc
    addresses = {ipaddress.ip_address(record[4][0]) for record in records}
    if not addresses or any(address.is_private or _is_protected(address) for address in addresses):
        raise UnsafeURL("Webhook hostname resolves to a private or protected network")
    return url


async def validate_slack_webhook_destination(url: str) -> str:
    """Accept only Slack's HTTPS incoming-webhook origin."""
    parsed = _parse_url(url, {"https"})
    if (parsed.hostname or "").lower() != "hooks.slack.com":
        raise UnsafeURL("Slack webhook must use https://hooks.slack.com")
    return await validate_public_webhook_destination(url)


def redact_url_credentials(url: str) -> str:
    """Mask a password embedded in a camera URL."""
    parsed = urlsplit(url)
    if not parsed.password:
        return url
    username = parsed.username or ""
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return parsed._replace(netloc=f"{username}:***@{host}{port}").geturl()
