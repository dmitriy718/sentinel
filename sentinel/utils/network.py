"""Outbound URL validation and pinned-IP HTTP/SMTP transport defenses."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import ipaddress
import os
import socket
import ssl
import typing
from urllib.parse import SplitResult, urlsplit

try:
    import httpcore
    from httpcore._backends.anyio import AnyIOBackend
    from httpcore._backends.sync import SyncBackend
    import httpx
    from httpx._config import DEFAULT_LIMITS, Limits, create_ssl_context
    from httpx._types import CertTypes

    _HAS_HTTPX = True
    _AsyncNetworkBackendBase: type[typing.Any] = httpcore.AsyncNetworkBackend
    _SyncNetworkBackendBase: type[typing.Any] = httpcore.NetworkBackend
    _AsyncHTTPTransportBase: type[typing.Any] = httpx.AsyncHTTPTransport
    _SyncHTTPTransportBase: type[typing.Any] = httpx.HTTPTransport
except ImportError:  # pragma: no cover - optional in GPU inference container
    httpcore = None  # type: ignore[assignment]
    AnyIOBackend = None  # type: ignore[assignment]
    SyncBackend = None  # type: ignore[assignment]
    httpx = None  # type: ignore[assignment]
    DEFAULT_LIMITS = None  # type: ignore[assignment]
    Limits = typing.Any  # type: ignore[assignment,misc]
    create_ssl_context = None  # type: ignore[assignment]
    CertTypes = typing.Any  # type: ignore[assignment,misc]
    _HAS_HTTPX = False
    _AsyncNetworkBackendBase = object
    _SyncNetworkBackendBase = object
    _AsyncHTTPTransportBase = object
    _SyncHTTPTransportBase = object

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
        "mediamtx",
        "nginx",
        "metadata.google.internal",
        "host.docker.internal",
    }
)

_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_IPV4_UNSPECIFIED_NET = ipaddress.ip_network("0.0.0.0/8")
_IPV4_LINK_LOCAL = ipaddress.ip_network("169.254.0.0/16")
_IPV6_LINK_LOCAL = ipaddress.ip_network("fe80::/10")
_IPV6_ULA = ipaddress.ip_network("fc00::/7")
_IPV6_6TO4 = ipaddress.ip_network("2002::/16")
_IPV6_TEREDO = ipaddress.ip_network("2001::/32")
_IPV6_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")

# Task-local handoff from validate_*_destination() to create_safe_public_async_client()
# so a single DNS lookup is pinned across validation and connect without re-resolving.
_LAST_VALIDATED_IPS: ContextVar[dict[tuple[str, int], list[str]] | None] = ContextVar(
    "_sentinel_last_validated_ips", default=None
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


def _parse_ip_address(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    return ipaddress.ip_address(cleaned)


def _normalize_connect_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> str:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)


def _is_disallowed_public_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """Return True if *addr* is non-public, tunneled/mapped private, CGNAT, or protected."""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return _is_disallowed_public_ip(addr.ipv4_mapped)
        if addr.sixtofour is not None or addr in _IPV6_6TO4:
            return True
        if addr.teredo is not None or addr in _IPV6_TEREDO:
            return True
        if addr in _IPV6_NAT64_WELL_KNOWN:
            embedded_v4 = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
            return _is_disallowed_public_ip(embedded_v4)
        if addr in _IPV6_LINK_LOCAL or addr in _IPV6_ULA:
            return True
    else:
        if addr in _CGNAT_NETWORK or addr in _IPV4_LINK_LOCAL:
            return True

    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
        or not addr.is_global
    )


def _is_protected(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for loopback, link-local, multicast, unspecified, or reserved IPs.

    Unlike ``_is_disallowed_public_ip``, this permits private RFC1918 LAN addresses
    for local RTSP cameras while still unwrapping IPv4-mapped, 6to4, Teredo, and
    NAT64 encodings so protected addresses cannot bypass the check via IPv6.
    """
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_protected(address.ipv4_mapped)
        if address.sixtofour is not None:
            return _is_protected(address.sixtofour)
        if address.teredo is not None:
            return any(_is_protected(v4) for v4 in address.teredo)
        if address in _IPV6_NAT64_WELL_KNOWN:
            embedded_v4 = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
            return _is_protected(embedded_v4)
        if address in _IPV6_LINK_LOCAL:
            return True
    else:
        if address in _IPV4_UNSPECIFIED_NET or address in _IPV4_LINK_LOCAL:
            return True

    return (
        address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    )


def _extract_validated_public_ips(records: list[tuple[typing.Any, ...]]) -> list[str]:
    """Validate every resolved address and return deduplicated IP strings in order."""
    validated: list[str] = []
    seen: set[str] = set()
    for record in records:
        sockaddr = record[4]
        raw_ip = str(sockaddr[0])
        addr = _parse_ip_address(raw_ip)
        if _is_disallowed_public_ip(addr):
            raise UnsafeURL("Webhook hostname resolves to a private or protected network")
        normalized = _normalize_connect_ip(addr)
        if normalized not in seen:
            seen.add(normalized)
            validated.append(normalized)
    if not validated:
        raise UnsafeURL("Webhook hostname resolves to a private or protected network")
    return validated


def _record_validated_ips(host: str, port: int, ips: list[str]) -> None:
    current = dict(_LAST_VALIDATED_IPS.get() or {})
    current[(host.strip().strip("[]").rstrip(".").lower(), int(port))] = list(ips)
    _LAST_VALIDATED_IPS.set(current)


def pop_validated_ips(url: str) -> dict[tuple[str, int], list[str]] | None:
    """Consume recently validated pinned IPs for *url* in the current task."""
    current = _LAST_VALIDATED_IPS.get()
    if not current:
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return None
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError:
        return None
    key = (host, int(port))
    ips = current.get(key)
    if not ips:
        return None
    remaining = {k: v for k, v in current.items() if k != key}
    _LAST_VALIDATED_IPS.set(remaining or None)
    return {key: list(ips)}


async def _resolve_and_validate_host_ips(hostname: str, port: int) -> list[str]:
    clean_host = (hostname or "").strip().strip("[]")
    if _is_internal_service_host(clean_host):
        raise UnsafeURL("Webhook URL cannot target localhost or internal services")
    try:
        literal = _parse_ip_address(clean_host)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_disallowed_public_ip(literal):
            raise UnsafeURL("Webhook URL must use a public destination")
        return [_normalize_connect_ip(literal)]

    loop = asyncio.get_running_loop()
    try:
        records = await loop.getaddrinfo(
            clean_host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeURL("Webhook hostname could not be resolved") from exc
    return _extract_validated_public_ips(records)


def _resolve_and_validate_host_ips_sync(hostname: str, port: int) -> list[str]:
    clean_host = (hostname or "").strip().strip("[]")
    if _is_internal_service_host(clean_host):
        raise UnsafeURL("Webhook URL cannot target localhost or internal services")
    try:
        literal = _parse_ip_address(clean_host)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_disallowed_public_ip(literal):
            raise UnsafeURL("Webhook URL must use a public destination")
        return [_normalize_connect_ip(literal)]

    try:
        records = socket.getaddrinfo(
            clean_host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeURL("Webhook hostname could not be resolved") from exc
    return _extract_validated_public_ips(records)


def validate_rtsp_url(url: str, *, resolve_dns: bool | None = None) -> str:
    """Validate a camera URL while allowing normal private-LAN cameras."""
    parsed = _parse_url(url, {"rtsp", "rtsps"})
    hostname = parsed.hostname or ""
    if _is_internal_service_host(hostname):
        raise UnsafeURL("Camera URL cannot target localhost or internal services")
    try:
        address = _parse_ip_address(hostname)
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
            resolved_ip = _parse_ip_address(record[4][0])
            if _is_protected(resolved_ip):
                raise UnsafeURL(
                    "Camera hostname resolves to a loopback, link-local, or reserved host"
                )
    return url


def validate_webhook_url_syntax(url: str, *, allow_http: bool = True) -> str:
    """Validate webhook syntax and reject obvious local/private/disallowed destinations."""
    schemes = {"https", "http"} if allow_http else {"https"}
    parsed = _parse_url(url, schemes)
    if parsed.username or parsed.password:
        raise UnsafeURL("Webhook URLs cannot contain credentials")
    hostname = (parsed.hostname or "").lower()
    if _is_internal_service_host(hostname):
        raise UnsafeURL("Webhook URL cannot target localhost or internal services")
    try:
        address = _parse_ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and _is_disallowed_public_ip(address):
        raise UnsafeURL("Webhook URL must use a public destination")
    return url


def _validate_smtp_host_and_port(host: str, port: int) -> tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    clean_host = (host or "").strip()
    if (
        not clean_host
        or len(clean_host) > 255
        or any(ord(ch) < 32 or ch.isspace() for ch in clean_host)
    ):
        raise UnsafeURL("SMTP hostname is invalid")
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise UnsafeURL("SMTP port is invalid")
    if _is_internal_service_host(clean_host):
        raise UnsafeURL("SMTP host cannot target localhost or internal services")
    try:
        address = _parse_ip_address(clean_host)
    except ValueError:
        address = None
    if address is not None and _is_disallowed_public_ip(address):
        raise UnsafeURL("SMTP host must use a public destination")
    return clean_host, address


async def validate_smtp_destination(
    host: str, port: int, *, resolve_dns: bool | None = None
) -> str:
    """Validate an outbound SMTP server host/port and block non-public targets."""
    clean_host, address = _validate_smtp_host_and_port(host, port)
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
        if not records:
            raise UnsafeURL("SMTP hostname resolves to a private or protected network")
        for record in records:
            addr = _parse_ip_address(record[4][0])
            if _is_disallowed_public_ip(addr):
                raise UnsafeURL(
                    "SMTP hostname resolves to a private or protected network"
                )
    return clean_host


async def resolve_and_validate_smtp_ips(host: str, port: int) -> tuple[str, list[str]]:
    """Resolve SMTP hostname once, validate every IP, and return (clean_host, ips)."""
    clean_host, address = _validate_smtp_host_and_port(host, port)
    if address is not None:
        return clean_host, [_normalize_connect_ip(address)]
    loop = asyncio.get_running_loop()
    try:
        records = await loop.getaddrinfo(
            clean_host, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise UnsafeURL("SMTP hostname could not be resolved") from exc
    validated: list[str] = []
    seen: set[str] = set()
    for record in records:
        addr = _parse_ip_address(record[4][0])
        if _is_disallowed_public_ip(addr):
            raise UnsafeURL("SMTP hostname resolves to a private or protected network")
        normalized = _normalize_connect_ip(addr)
        if normalized not in seen:
            seen.add(normalized)
            validated.append(normalized)
    if not validated:
        raise UnsafeURL("SMTP hostname resolves to a private or protected network")
    return clean_host, validated


async def resolve_and_validate_public_ips(
    url: str, *, allow_http: bool = False
) -> tuple[SplitResult, list[str]]:
    """Resolve DNS once, reject if any returned IP is disallowed, and return (parsed, ips)."""
    cleaned = validate_webhook_url_syntax(url, allow_http=allow_http)
    parsed = _parse_url(cleaned, {"https", "http"} if allow_http else {"https"})
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    hostname = parsed.hostname or ""
    ips = await _resolve_and_validate_host_ips(hostname, port)
    _record_validated_ips(hostname, port, ips)
    return parsed, ips


def resolve_and_validate_public_ips_sync(
    url: str, *, allow_http: bool = False
) -> tuple[SplitResult, list[str]]:
    """Synchronous counterpart of ``resolve_and_validate_public_ips``."""
    cleaned = validate_webhook_url_syntax(url, allow_http=allow_http)
    parsed = _parse_url(cleaned, {"https", "http"} if allow_http else {"https"})
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    hostname = parsed.hostname or ""
    ips = _resolve_and_validate_host_ips_sync(hostname, port)
    return parsed, ips


async def validate_public_webhook_destination(url: str) -> str:
    """Resolve every webhook address and reject private/protected networks."""
    await resolve_and_validate_public_ips(url, allow_http=True)
    return url


async def validate_slack_webhook_destination(url: str) -> str:
    """Accept only Slack's HTTPS incoming-webhook origin."""
    parsed = _parse_url(url, {"https"})
    if (parsed.hostname or "").lower() != "hooks.slack.com":
        raise UnsafeURL("Slack webhook must use https://hooks.slack.com")
    await resolve_and_validate_public_ips(url, allow_http=False)
    return url


def _verify_connected_peer(stream: typing.Any) -> None:
    """Verify the actual connected TCP peer IP is public (defense-in-depth)."""
    peer = None
    if hasattr(stream, "get_extra_info"):
        peer = stream.get_extra_info("server_addr")
        if peer is None:
            sock = stream.get_extra_info("socket")
            if sock is not None and hasattr(sock, "getpeername"):
                try:
                    peer = sock.getpeername()
                except OSError:
                    peer = None
    if isinstance(peer, tuple) and peer:
        peer_addr = _parse_ip_address(str(peer[0]))
        if _is_disallowed_public_ip(peer_addr):
            raise UnsafeURL(
                f"Connected peer {peer[0]} is in a private or protected network"
            )


class _PinnedPublicAsyncNetworkBackend(_AsyncNetworkBackendBase):
    """Async network backend that resolves once and dials only validated public IPs."""

    def __init__(
        self,
        *,
        inner: httpcore.AsyncNetworkBackend | None = None,
        pinned_ips: dict[tuple[str, int], list[str]] | None = None,
    ) -> None:
        if not _HAS_HTTPX:
            raise RuntimeError("httpx and httpcore are required for pinned outbound clients")
        self._inner = inner or AnyIOBackend()
        self._pinned_ips: dict[tuple[str, int], list[str]] = {}
        if pinned_ips:
            for (host, port), ips in pinned_ips.items():
                key = (host.strip().strip("[]").rstrip(".").lower(), int(port))
                validated: list[str] = []
                for ip_str in ips:
                    addr = _parse_ip_address(ip_str)
                    if _is_disallowed_public_ip(addr):
                        raise UnsafeURL(
                            "Pinned destination includes a private or protected IP"
                        )
                    validated.append(_normalize_connect_ip(addr))
                if validated:
                    self._pinned_ips[key] = validated

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        key = (host.strip().strip("[]").rstrip(".").lower(), int(port))
        target_ips = self._pinned_ips.get(key)
        if not target_ips:
            target_ips = await _resolve_and_validate_host_ips(host, port)
            self._pinned_ips[key] = list(target_ips)

        last_exc: Exception | None = None
        for ip_str in target_ips:
            addr = _parse_ip_address(ip_str)
            if _is_disallowed_public_ip(addr):
                raise UnsafeURL("Outbound IP is in a private or protected network")
            try:
                stream = await self._inner.connect_tcp(
                    host=ip_str,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last_exc = exc
                continue

            try:
                _verify_connected_peer(stream)
            except Exception:
                await stream.aclose()
                raise
            return stream

        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise UnsafeURL("Unix domain sockets are forbidden for public outbound requests")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _PinnedPublicSyncNetworkBackend(_SyncNetworkBackendBase):
    """Sync network backend that resolves once and dials only validated public IPs."""

    def __init__(
        self,
        *,
        inner: httpcore.NetworkBackend | None = None,
        pinned_ips: dict[tuple[str, int], list[str]] | None = None,
    ) -> None:
        if not _HAS_HTTPX:
            raise RuntimeError("httpx and httpcore are required for pinned outbound clients")
        self._inner = inner or SyncBackend()
        self._pinned_ips: dict[tuple[str, int], list[str]] = {}
        if pinned_ips:
            for (host, port), ips in pinned_ips.items():
                key = (host.strip().strip("[]").rstrip(".").lower(), int(port))
                validated: list[str] = []
                for ip_str in ips:
                    addr = _parse_ip_address(ip_str)
                    if _is_disallowed_public_ip(addr):
                        raise UnsafeURL(
                            "Pinned destination includes a private or protected IP"
                        )
                    validated.append(_normalize_connect_ip(addr))
                if validated:
                    self._pinned_ips[key] = validated

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.NetworkStream:
        key = (host.strip().strip("[]").rstrip(".").lower(), int(port))
        target_ips = self._pinned_ips.get(key)
        if not target_ips:
            target_ips = _resolve_and_validate_host_ips_sync(host, port)
            self._pinned_ips[key] = list(target_ips)

        last_exc: Exception | None = None
        for ip_str in target_ips:
            addr = _parse_ip_address(ip_str)
            if _is_disallowed_public_ip(addr):
                raise UnsafeURL("Outbound IP is in a private or protected network")
            try:
                stream = self._inner.connect_tcp(
                    host=ip_str,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last_exc = exc
                continue

            try:
                _verify_connected_peer(stream)
            except Exception:
                stream.close()
                raise
            return stream

        assert last_exc is not None
        raise last_exc

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.NetworkStream:
        raise UnsafeURL("Unix domain sockets are forbidden for public outbound requests")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class PinnedPublicAsyncTransport(_AsyncHTTPTransportBase):
    """HTTPX async transport pinning each connection to a validated public IP.

    Preserves the original ``Host`` header and TLS SNI ``sni_hostname`` while
    never performing a second DNS lookup after validation.
    """

    def __init__(
        self,
        *,
        allow_http: bool = False,
        reject_redirects: bool = False,
        pinned_ips: dict[tuple[str, int], list[str]] | None = None,
        network_backend: httpcore.AsyncNetworkBackend | None = None,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        http1: bool = True,
        http2: bool = False,
        limits: Limits = DEFAULT_LIMITS,
        retries: int = 0,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> None:
        if not _HAS_HTTPX:
            raise RuntimeError("httpx and httpcore are required for pinned outbound clients")
        self._allow_http = allow_http
        self._reject_redirects = reject_redirects
        ssl_context = create_ssl_context(verify=verify, cert=cert, trust_env=False)
        self._pinned_backend = _PinnedPublicAsyncNetworkBackend(
            inner=network_backend,
            pinned_ips=pinned_ips,
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            socket_options=socket_options,
            network_backend=self._pinned_backend,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        validate_webhook_url_syntax(str(request.url), allow_http=self._allow_http)
        if request.url.scheme == "https" and request.url.host:
            request.extensions.setdefault("sni_hostname", request.url.host)
        response = await super().handle_async_request(request)
        if self._reject_redirects and 300 <= response.status_code < 400:
            await response.aclose()
            raise UnsafeURL(
                f"Redirects are forbidden for public outbound requests (HTTP {response.status_code})"
            )
        return response


class PinnedPublicSyncTransport(_SyncHTTPTransportBase):
    """Synchronous counterpart of ``PinnedPublicAsyncTransport``."""

    def __init__(
        self,
        *,
        allow_http: bool = False,
        reject_redirects: bool = False,
        pinned_ips: dict[tuple[str, int], list[str]] | None = None,
        network_backend: httpcore.NetworkBackend | None = None,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        http1: bool = True,
        http2: bool = False,
        limits: Limits = DEFAULT_LIMITS,
        retries: int = 0,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> None:
        if not _HAS_HTTPX:
            raise RuntimeError("httpx and httpcore are required for pinned outbound clients")
        self._allow_http = allow_http
        self._reject_redirects = reject_redirects
        ssl_context = create_ssl_context(verify=verify, cert=cert, trust_env=False)
        self._pinned_backend = _PinnedPublicSyncNetworkBackend(
            inner=network_backend,
            pinned_ips=pinned_ips,
        )
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            socket_options=socket_options,
            network_backend=self._pinned_backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        validate_webhook_url_syntax(str(request.url), allow_http=self._allow_http)
        if request.url.scheme == "https" and request.url.host:
            request.extensions.setdefault("sni_hostname", request.url.host)
        response = super().handle_request(request)
        if self._reject_redirects and 300 <= response.status_code < 400:
            response.close()
            raise UnsafeURL(
                f"Redirects are forbidden for public outbound requests (HTTP {response.status_code})"
            )
        return response


def create_safe_public_async_client(
    *,
    timeout: float | httpx.Timeout = 10.0,
    allow_http: bool = False,
    reject_redirects: bool = False,
    pinned_ips: dict[tuple[str, int], list[str]] | None = None,
    network_backend: httpcore.AsyncNetworkBackend | None = None,
    client_cls: type[httpx.AsyncClient] | None = None,
    **kwargs: typing.Any,
) -> httpx.AsyncClient:
    """Create an ``httpx.AsyncClient`` hardened against SSRF and DNS rebinding."""
    if not _HAS_HTTPX:
        raise RuntimeError("httpx and httpcore are required for pinned outbound clients")
    if kwargs.pop("follow_redirects", False):
        raise ValueError("follow_redirects=True is forbidden for public outbound clients")
    if kwargs.pop("trust_env", False):
        raise ValueError("trust_env=True is forbidden for public outbound clients")
    if "proxy" in kwargs or "proxies" in kwargs or "mounts" in kwargs:
        raise ValueError("Custom proxies/mounts are forbidden for public outbound clients")

    transport = kwargs.pop("transport", None)
    if transport is None:
        transport = PinnedPublicAsyncTransport(
            allow_http=allow_http,
            reject_redirects=reject_redirects,
            pinned_ips=pinned_ips,
            network_backend=network_backend,
        )
    elif not isinstance(transport, PinnedPublicAsyncTransport):
        raise ValueError("transport must be a PinnedPublicAsyncTransport instance")

    cls = client_cls or httpx.AsyncClient
    return cls(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=timeout,
        **kwargs,
    )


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
