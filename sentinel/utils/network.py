"""Outbound URL validation for cameras, webhooks, and integrations."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import SplitResult, urlsplit

INTERNAL_SERVICE_HOSTS: frozenset[str] = frozenset(
    {
        "redis",
        "redis-transient",
        "faces",
        "api",
        "worker",
        "inference",
        "watchdog",
        "postgres",
        "db",
        "metadata.google.internal",
        "host.docker.internal",
    }
)


class UnsafeURL(ValueError):
    """Raised when an outbound destination crosses a protected boundary."""


def _current_env() -> str:
    return (
        os.environ.get("SENTINEL_ENVIRONMENT")
        or os.environ.get("SENTINEL_ENV")
        or "development"
    ).strip().lower()


def _is_internal_service_host(hostname: str) -> bool:
    host = hostname.strip().rstrip(".").lower()
    if not host:
        return True
    if host == "localhost" or host.endswith(".localhost"):
        return True
    if host in INTERNAL_SERVICE_HOSTS or host.startswith("redis"):
        return True
    first_label = host.split(".", 1)[0]
    if first_label in INTERNAL_SERVICE_HOSTS and host.endswith(
        (".internal", ".docker", ".svc", ".cluster.local")
    ):
        return True
    return False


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


def validate_rtsp_url(url: str, *, resolve_dns: bool | None = None) -> str:
    """Validate a camera URL while allowing normal private-LAN cameras."""
    parsed = _parse_url(url, {"rtsp", "rtsps"})
    hostname = parsed.hostname or ""
    if _is_internal_service_host(hostname):
        raise UnsafeURL("Camera URL cannot target localhost or internal services")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and _is_protected(address):
        raise UnsafeURL("Camera URL cannot target loopback, link-local, or reserved hosts")

    env = _current_env()
    should_resolve = (env != "test") if resolve_dns is None else bool(resolve_dns)
    if address is None and should_resolve:
        port = parsed.port or (322 if parsed.scheme.lower() == "rtsps" else 554)
        try:
            records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            if env == "production":
                raise UnsafeURL("Camera hostname could not be resolved") from exc
            records = []
        for record in records:
            resolved_ip = ipaddress.ip_address(record[4][0])
            if _is_protected(resolved_ip):
                raise UnsafeURL(
                    "Camera hostname resolves to a loopback, link-local, or reserved host"
                )
    return url


def validate_webhook_url_syntax(url: str) -> str:
    """Validate webhook syntax and reject obvious local destinations."""
    parsed = _parse_url(url, {"https", "http"})
    if parsed.username or parsed.password:
        raise UnsafeURL("Webhook URLs cannot contain credentials")
    hostname = (parsed.hostname or "").lower()
    if _is_internal_service_host(hostname):
        raise UnsafeURL("Webhook URL cannot target localhost or internal services")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and (address.is_private or _is_protected(address)):
        raise UnsafeURL("Webhook URL must use a public destination")
    return url


async def validate_smtp_destination(
    host: str, port: int, *, resolve_dns: bool | None = None
) -> str:
    """Validate an outbound SMTP server host/port and block internal/protected targets."""
    clean_host = (host or "").strip()
    if (
        not clean_host
        or len(clean_host) > 255
        or any(ord(ch) < 32 or ch.isspace() for ch in clean_host)
    ):
        raise UnsafeURL("SMTP hostname is invalid")
    if not isinstance(port, int) or not (1 <= port <= 65535):
        raise UnsafeURL("SMTP port is invalid")
    if _is_internal_service_host(clean_host):
        raise UnsafeURL("SMTP host cannot target localhost or internal services")
    try:
        address = ipaddress.ip_address(clean_host.strip("[]"))
    except ValueError:
        address = None
    if address is not None and _is_protected(address):
        raise UnsafeURL("SMTP host cannot target loopback, link-local, or reserved hosts")

    env = _current_env()
    should_resolve = (env != "test") if resolve_dns is None else bool(resolve_dns)
    if address is None and should_resolve:
        loop = asyncio.get_running_loop()
        try:
            records = await loop.getaddrinfo(
                clean_host, port, type=socket.SOCK_STREAM
            )
        except socket.gaierror as exc:
            raise UnsafeURL("SMTP hostname could not be resolved") from exc
        addresses = {ipaddress.ip_address(record[4][0]) for record in records}
        if not addresses or any(_is_protected(addr) for addr in addresses):
            raise UnsafeURL(
                "SMTP hostname resolves to a loopback, link-local, or reserved host"
            )
    return clean_host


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
