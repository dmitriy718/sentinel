"""Tests for Rank 9 outbound SSRF defenses: IPv6/CGNAT filtering, IP pinning,
DNS rebinding defense, non-redirect enforcement, SMTP peer verification, and S3 probes."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpcore
import httpx
import pytest

from sentinel.notifications.email import send_email_alert
from sentinel.notifications.slack import send_slack_alert
from sentinel.notifications.webhook import deliver_webhook_attempt
from sentinel.remote import HeartbeatClient
from sentinel.utils.network import (
    PinnedPublicAsyncTransport,
    UnsafeURL,
    _is_disallowed_public_ip,
    create_safe_public_async_client,
    resolve_and_validate_public_ips,
    validate_public_webhook_destination,
    validate_rtsp_url,
    validate_smtp_destination,
    validate_webhook_url_syntax,
)


class _RecordingAsyncStream(httpcore.AsyncNetworkStream):
    """Fake AsyncNetworkStream recording TLS SNI and raw HTTP/1.1 bytes."""

    def __init__(
        self,
        *,
        peer_ip: str,
        peer_port: int,
        response_bytes: bytes,
        records: dict,
    ) -> None:
        self._peer = (peer_ip, peer_port)
        self._response = bytearray(response_bytes)
        self._records = records
        self._closed = False

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self._response:
            return b""
        chunk = bytes(self._response[:max_bytes])
        del self._response[:max_bytes]
        return chunk

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._records["written"].extend(buffer)

    async def aclose(self) -> None:
        self._closed = True

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self._records["sni_hostnames"].append(server_hostname)
        return self

    def get_extra_info(self, info: str):
        if info == "server_addr":
            return self._peer
        return None


class _RecordingAsyncBackend(httpcore.AsyncNetworkBackend):
    """Fake inner network backend capturing every dialed TCP IP/port."""

    def __init__(self, response_bytes: bytes, *, override_peer_ip: str | None = None) -> None:
        self._response_bytes = response_bytes
        self._override_peer_ip = override_peer_ip
        self.dialed: list[tuple[str, int]] = []
        self.sni_hostnames: list[str | None] = []
        self.written = bytearray()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        self.dialed.append((host, port))
        return _RecordingAsyncStream(
            peer_ip=self._override_peer_ip or host,
            peer_port=port,
            response_bytes=self._response_bytes,
            records={"sni_hostnames": self.sni_hostnames, "written": self.written},
        )

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options=None
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("connect_unix_socket must never be reached")

    async def sleep(self, seconds: float) -> None:
        return None


def _gai_records(ip: str, port: int = 443):
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address):
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0))]
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]


# ---------------------------------------------------------------------------
# 1. IPv6, IPv4-mapped, 6to4, Teredo, CGNAT, link-local, ULA, RFC1918 defenses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ip_literal",
    [
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.1",
        "::ffff:100.64.0.1",
        "2002:7f00:0001::1",  # 6to4 -> 127.0.0.1
        "2002:a9fe:a9fe::1",  # 6to4 -> 169.254.169.254
        "2001:0000:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "64:ff9b::169.254.169.254",  # NAT64 -> IMDS
        "100.64.0.1",  # CGNAT
        "100.127.255.254",  # CGNAT upper edge
        "169.254.169.254",  # IPv4 link-local / IMDS
        "fe80::1",  # IPv6 link-local
        "fc00::1",  # IPv6 ULA
        "fd00:ec2::254",  # AWS IPv6 IMDS
        "127.0.0.1",
        "::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "0.0.0.0",
        "224.0.0.1",
    ],
)
def test_disallowed_public_ip_rejects_ipv6_cgnat_and_private_ranges(ip_literal: str):
    addr = ipaddress.ip_address(ip_literal)
    assert _is_disallowed_public_ip(addr) is True

    url_host = f"[{ip_literal}]" if ":" in ip_literal else ip_literal
    with pytest.raises(UnsafeURL):
        validate_webhook_url_syntax(f"https://{url_host}/hook")


@pytest.mark.parametrize(
    "public_ip",
    [
        "93.184.216.34",
        "1.1.1.1",
        "2606:2800:220:1:248:1893:25c8:1946",
    ],
)
def test_disallowed_public_ip_allows_global_public_addresses(public_ip: str):
    addr = ipaddress.ip_address(public_ip)
    assert _is_disallowed_public_ip(addr) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resolved_ip",
    [
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.1",
        "2002:7f00:0001::1",
        "2001:0000:4136:e378:8000:63bf:3fff:fdd2",
        "100.64.0.1",
        "fe80::1",
        "fc00::1",
    ],
)
async def test_dns_resolution_rejects_disallowed_ipv6_and_cgnat_for_webhooks_and_smtp(
    resolved_ip: str,
):
    with patch("socket.getaddrinfo", return_value=_gai_records(resolved_ip, 443)):
        with pytest.raises(UnsafeURL):
            await resolve_and_validate_public_ips("https://evil.example.com/hook")
        with pytest.raises(UnsafeURL):
            await validate_public_webhook_destination("https://evil.example.com/hook")
        with pytest.raises(UnsafeURL):
            await validate_smtp_destination("mail.example.com", 587, resolve_dns=True)


def test_rtsp_still_allows_private_lan_but_blocks_ipv4_mapped_loopback_and_imds():
    assert validate_rtsp_url("rtsp://192.168.1.50:554/stream1") == "rtsp://192.168.1.50:554/stream1"
    for blocked in (
        "rtsp://[::ffff:127.0.0.1]:554/live",
        "rtsp://[::ffff:169.254.169.254]/latest",
        "rtsp://[2002:7f00:0001::1]/live",
        "rtsp://[fe80::1]/live",
    ):
        with pytest.raises(UnsafeURL):
            validate_rtsp_url(blocked)


# ---------------------------------------------------------------------------
# 2. DNS rebinding defense: PinnedPublicAsyncTransport dials ONLY call #1 IP
#    with original Host header and TLS sni_hostname
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pinned_transport_defeats_dns_rebinding_preserves_host_and_sni():
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    backend = _RecordingAsyncBackend(
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
    )
    transport = PinnedPublicAsyncTransport(network_backend=backend)

    with patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo):
        async with create_safe_public_async_client(
            transport=transport, timeout=5.0
        ) as client:
            assert client.follow_redirects is False
            resp = await client.post(
                "https://rebind.example.com/webhook",
                content=b'{"ok":true}',
            )

    assert resp.status_code == 200
    assert resp.text == "ok"
    assert gai_calls == 1, "DNS must be resolved strictly once (no rebind lookup)"
    assert backend.dialed == [("93.184.216.34", 443)]
    assert backend.sni_hostnames == ["rebind.example.com"]
    raw_req = backend.written.decode("latin1")
    assert "POST /webhook HTTP/1.1\r\n" in raw_req
    assert "Host: rebind.example.com\r\n" in raw_req


@pytest.mark.asyncio
async def test_pinned_transport_rejects_dual_record_public_plus_private():
    def mixed_getaddrinfo(host, port, *args, **kwargs):
        return _gai_records("93.184.216.34", port) + _gai_records("127.0.0.1", port)

    backend = _RecordingAsyncBackend(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    transport = PinnedPublicAsyncTransport(network_backend=backend)

    with patch("socket.getaddrinfo", side_effect=mixed_getaddrinfo):
        async with create_safe_public_async_client(transport=transport) as client:
            with pytest.raises(UnsafeURL):
                await client.get("https://dual.example.com/")
    assert backend.dialed == []


@pytest.mark.asyncio
async def test_pinned_transport_rejects_peer_ip_mismatch_and_forbids_redirects_or_trust_env():
    # Safe client factory must refuse follow_redirects=True and trust_env=True
    with pytest.raises(ValueError, match="follow_redirects"):
        create_safe_public_async_client(follow_redirects=True)
    with pytest.raises(ValueError, match="trust_env"):
        create_safe_public_async_client(trust_env=True)

    # Even if socket peer magically resolved to loopback, defense-in-depth peer check rejects it
    backend = _RecordingAsyncBackend(
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok",
        override_peer_ip="127.0.0.1",
    )
    transport = PinnedPublicAsyncTransport(network_backend=backend)
    with patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)):
        async with create_safe_public_async_client(transport=transport) as client:
            with pytest.raises(UnsafeURL, match="Connected peer"):
                await client.get("https://hooks.example.com/")

    # Even if someone constructs httpx.AsyncClient(..., follow_redirects=True) directly with
    # PinnedPublicAsyncTransport, redirecting to IMDS is blocked before connecting.
    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    direct_transport = PinnedPublicAsyncTransport(
        allow_http=True, network_backend=redirect_backend
    )
    with patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)):
        async with httpx.AsyncClient(
            transport=direct_transport, follow_redirects=True, trust_env=False
        ) as raw_client:
            with pytest.raises(UnsafeURL):
                await raw_client.get("https://hooks.example.com/start")
    assert redirect_backend.dialed == [("93.184.216.34", 443)]

    # And reject_redirects=True blocks even 3xx responses directly
    strict_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: https://other.example.com/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    strict_transport = PinnedPublicAsyncTransport(
        reject_redirects=True, network_backend=strict_backend
    )
    with patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)):
        async with create_safe_public_async_client(transport=strict_transport) as client:
            with pytest.raises(UnsafeURL, match="Redirects are forbidden"):
                await client.get("https://hooks.example.com/start")


# ---------------------------------------------------------------------------
# 3. Redirect 302 -> IMDS is NOT followed and treated as non-2xx failure
#    in webhook.py and slack.py (plus single-DNS pinned delivery)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_delivery_pins_dns_and_treats_302_to_imds_as_failure():
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    webhook = SimpleNamespace(
        id=42,
        url="https://hooks.example.com/events",
        secret="unit-test-secret",
    )

    with (
        patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo),
        patch("sentinel.utils.network.AnyIOBackend", return_value=redirect_backend),
    ):
        ok, status_code, error = await deliver_webhook_attempt(
            webhook,
            event="alert.created",
            data={"alert_id": 1},
            delivery_id="deliv-302",
        )

    assert ok is False
    assert status_code is None
    assert error == "destination_rejected"
    assert gai_calls == 1
    assert redirect_backend.dialed == [("93.184.216.34", 443)]
    assert redirect_backend.sni_hostnames == ["hooks.example.com"]
    assert b"Host: hooks.example.com\r\n" in redirect_backend.written


@pytest.mark.asyncio
async def test_slack_delivery_pins_dns_and_treats_302_to_imds_as_failure():
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )

    with (
        patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo),
        patch("sentinel.utils.network.AnyIOBackend", return_value=redirect_backend),
    ):
        ok = await send_slack_alert(
            webhook_url="https://hooks.slack.com/services/T0/B0/secret",
            text="Intrusion alert",
            severity="high",
        )

    assert ok is False
    assert gai_calls == 1
    assert redirect_backend.dialed == [("93.184.216.34", 443)]
    assert redirect_backend.sni_hostnames == ["hooks.slack.com"]
    assert b"Host: hooks.slack.com\r\n" in redirect_backend.written


# ---------------------------------------------------------------------------
# 4. SMTP delivery: pins resolved IP, preserves TLS SNI hostname,
#    and refuses private/rebound peer addresses before AUTH/DATA
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_email_pins_resolved_ip_and_passes_original_hostname_for_tls_sni():
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    connected_targets: list[tuple[str, int]] = []
    fake_sock = MagicMock(spec=socket.socket)
    fake_sock.getpeername.return_value = ("93.184.216.34", 587)

    async def fake_sock_connect(sock, address):
        connected_targets.append(address)

    captured_smtp_kwargs: dict = {}
    mock_smtp = AsyncMock()
    mock_smtp.is_connected = True
    mock_smtp.get_transport_info = MagicMock(return_value=fake_sock)
    mock_smtp.close = MagicMock()

    def make_smtp(**kwargs):
        captured_smtp_kwargs.update(kwargs)
        return mock_smtp

    loop = MagicMock()
    loop.getaddrinfo = AsyncMock(
        side_effect=lambda h, p, **kw: rebinding_getaddrinfo(h, p)
    )
    loop.sock_connect = AsyncMock(side_effect=fake_sock_connect)

    with (
        patch("asyncio.get_running_loop", return_value=loop),
        patch("sentinel.notifications.email.socket.socket", return_value=fake_sock),
        patch("sentinel.notifications.email.aiosmtplib.SMTP", side_effect=make_smtp),
    ):
        ok = await send_email_alert(
            to_email="sec@example.com",
            subject="Alert",
            body_text="Perimeter alert",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="alerts@example.com",
            smtp_password="smtp-secret-value",
            use_tls=True,
        )

    assert ok is True
    assert gai_calls == 1
    assert connected_targets == [("93.184.216.34", 587)]
    assert captured_smtp_kwargs["hostname"] == "smtp.example.com"
    assert captured_smtp_kwargs["sock"] is fake_sock
    assert "port" not in captured_smtp_kwargs
    assert captured_smtp_kwargs["validate_certs"] is True
    assert captured_smtp_kwargs["start_tls"] is True
    mock_smtp.login.assert_awaited_once_with("alerts@example.com", "smtp-secret-value")
    mock_smtp.send_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_peer_ip",
    ["127.0.0.1", "169.254.169.254", "10.0.0.5", "100.64.0.10", "::ffff:127.0.0.1"],
)
async def test_email_refuses_private_or_rebound_peer_before_auth_and_data(bad_peer_ip: str):
    fake_sock = MagicMock(spec=socket.socket)
    fake_sock.getpeername.return_value = (bad_peer_ip, 587)

    loop = MagicMock()
    loop.getaddrinfo = AsyncMock(return_value=_gai_records("93.184.216.34", 587))
    loop.sock_connect = AsyncMock(return_value=None)

    with (
        patch("asyncio.get_running_loop", return_value=loop),
        patch("sentinel.notifications.email.socket.socket", return_value=fake_sock),
        patch("sentinel.notifications.email.aiosmtplib.SMTP") as smtp_cls,
    ):
        ok = await send_email_alert(
            to_email="sec@example.com",
            subject="Alert",
            body_text="Perimeter alert",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="alerts@example.com",
            smtp_password="smtp-secret-value",
        )

    assert ok is False
    fake_sock.close.assert_called()
    smtp_cls.assert_not_called()


@pytest.mark.asyncio
async def test_email_refuses_disallowed_transport_peer_before_login_or_send():
    good_sock = MagicMock(spec=socket.socket)
    good_sock.getpeername.return_value = ("93.184.216.34", 587)
    rebound_sock = MagicMock(spec=socket.socket)
    rebound_sock.getpeername.return_value = ("169.254.169.254", 587)

    mock_smtp = AsyncMock()
    mock_smtp.is_connected = True
    mock_smtp.get_transport_info = MagicMock(return_value=rebound_sock)
    mock_smtp.close = MagicMock()

    loop = MagicMock()
    loop.getaddrinfo = AsyncMock(return_value=_gai_records("93.184.216.34", 587))
    loop.sock_connect = AsyncMock(return_value=None)

    with (
        patch("asyncio.get_running_loop", return_value=loop),
        patch("sentinel.notifications.email.socket.socket", return_value=good_sock),
        patch("sentinel.notifications.email.aiosmtplib.SMTP", return_value=mock_smtp),
    ):
        ok = await send_email_alert(
            to_email="sec@example.com",
            subject="Alert",
            body_text="Perimeter alert",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="alerts@example.com",
            smtp_password="smtp-secret-value",
        )

    assert ok is False
    mock_smtp.login.assert_not_called()
    mock_smtp.send_message.assert_not_called()


# ---------------------------------------------------------------------------
# 5. S3 archive probe=true uses pinned transport and blocks private/rebound
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_archive_probe_pins_resolved_ip_and_blocks_private_rebind(authed_client):
    # Private / IPv6-mapped / CGNAT endpoints rejected at configuration time
    for bad_endpoint in (
        "https://169.254.169.254",
        "https://100.64.0.1:9000",
        "https://[::ffff:127.0.0.1]:9000",
        "https://[2002:7f00:0001::1]:9000",
    ):
        bad_res = await authed_client.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": bad_endpoint,
                "bucket_name": "sentinel-archive",
                "region_name": "us-east-1",
                "access_key_id": "KEY_REAL_1",
                "secret_access_key": "SECRET_REAL_1",
            },
        )
        assert bad_res.status_code == 400

    # Configure public S3 endpoint (resolved once to 93.184.216.34)
    with patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)):
        upd = await authed_client.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": "https://s3.example.com",
                "bucket_name": "sentinel-archive",
                "region_name": "us-east-1",
                "access_key_id": "KEY_REAL_1",
                "secret_access_key": "SECRET_REAL_1",
            },
        )
        assert upd.status_code == 200

    # DNS rebinding during probe=true: call #1 -> public IP, call #2 -> loopback
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    probe_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"
    )
    with (
        patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo),
        patch("sentinel.utils.network.AnyIOBackend", return_value=probe_backend),
    ):
        probe_res = await authed_client.post("/api/s3-archive/test-connection?probe=true")

    assert probe_res.status_code == 200
    body = probe_res.json()
    assert body["status"] == "completed"
    assert body["verified"] is True
    assert gai_calls == 1
    assert probe_backend.dialed == [("93.184.216.34", 443)]
    assert probe_backend.sni_hostnames == ["s3.example.com"]
    assert b"Host: s3.example.com\r\n" in probe_backend.written

    # If DNS already points to private/metadata IP at probe time, reject with 400 and zero dials
    blocked_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
    )
    with (
        patch(
            "socket.getaddrinfo",
            return_value=_gai_records("::ffff:169.254.169.254", 443),
        ),
        patch("sentinel.utils.network.AnyIOBackend", return_value=blocked_backend),
    ):
        blocked_res = await authed_client.post("/api/s3-archive/test-connection?probe=true")
    assert blocked_res.status_code == 400
    assert blocked_backend.dialed == []


# ---------------------------------------------------------------------------
# 6. Remote heartbeat client uses pinned transport & defeats DNS rebinding
# ---------------------------------------------------------------------------


def test_remote_heartbeat_pins_dns_and_rejects_redirects():
    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    hb_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    hb = HeartbeatClient(admin_url="https://telemetry.example.com", api_key="k")
    with (
        patch.object(hb, "_build_payload", return_value={"online": True}),
        patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo),
        patch("sentinel.utils.network.AnyIOBackend", return_value=hb_backend),
    ):
        ok = hb._send_heartbeat()

    assert ok is False
    assert gai_calls == 1
    assert hb_backend.dialed == [("93.184.216.34", 443)]
    assert hb_backend.sni_hostnames == ["telemetry.example.com"]


# ---------------------------------------------------------------------------
# 7. SSO OIDC token & userinfo calls use pinned transport & reject redirects
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sso_oidc_pins_dns_and_rejects_redirects():
    from sentinel.auth.sso import OIDCClient, SSOAuthenticationError

    gai_calls = 0

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    provider = SimpleNamespace(
        id=7,
        issuer_url="https://idp.example.com",
        token_endpoint="https://idp.example.com/oauth2/token",
        userinfo_endpoint="https://idp.example.com/oauth2/userinfo",
        client_id="sentinel-client",
        client_secret="idp-secret",
    )

    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    with (
        patch("socket.getaddrinfo", side_effect=rebinding_getaddrinfo),
        patch("sentinel.utils.network.AnyIOBackend", return_value=redirect_backend),
    ):
        with pytest.raises(SSOAuthenticationError):
            await OIDCClient.exchange_code_for_tokens(
                provider, "code-1", "https://sentinel.example.com/cb", "verifier-1"
            )

    assert gai_calls == 1
    assert redirect_backend.dialed == [("93.184.216.34", 443)]
    assert redirect_backend.sni_hostnames == ["idp.example.com"]
    assert b"Host: idp.example.com\r\n" in redirect_backend.written


# ---------------------------------------------------------------------------
# 8. TSA anchoring pinned sync transport, S3/Slack redirect rejection &
#    production HTTPS-only webhook enforcement (F-06 / Rank 9)
# ---------------------------------------------------------------------------


class _RecordingSyncStream(httpcore.NetworkStream):
    """Fake sync NetworkStream recording TLS SNI and raw HTTP/1.1 bytes."""

    def __init__(
        self,
        *,
        peer_ip: str,
        peer_port: int,
        response_bytes: bytes,
        records: dict,
    ) -> None:
        self._peer = (peer_ip, peer_port)
        self._response = bytearray(response_bytes)
        self._records = records

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self._response:
            return b""
        chunk = bytes(self._response[:max_bytes])
        del self._response[:max_bytes]
        return chunk

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._records["written"].extend(buffer)

    def close(self) -> None:
        return None

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        self._records["sni_hostnames"].append(server_hostname)
        return self

    def get_extra_info(self, info: str):
        if info == "server_addr":
            return self._peer
        return None


class _RecordingSyncBackend(httpcore.NetworkBackend):
    """Fake sync inner network backend capturing every dialed TCP IP/port."""

    def __init__(self, response_bytes: bytes) -> None:
        self._response_bytes = response_bytes
        self.dialed: list[tuple[str, int]] = []
        self.sni_hostnames: list[str | None] = []
        self.written = bytearray()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.NetworkStream:
        self.dialed.append((host, port))
        return _RecordingSyncStream(
            peer_ip=host,
            peer_port=port,
            response_bytes=self._response_bytes,
            records={"sni_hostnames": self.sni_hostnames, "written": self.written},
        )

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options=None
    ) -> httpcore.NetworkStream:
        raise AssertionError("connect_unix_socket must never be reached")

    def sleep(self, seconds: float) -> None:
        return None


def test_tsa_background_anchor_uses_pinned_sync_transport_and_rejects_ssrf_and_redirects():
    import hashlib

    from sentinel.provenance.c2pa_tsa import TSABackgroundAnchor

    digest = hashlib.sha256(b"evidence-manifest").digest()

    # 1. Plain HTTP and private/IMDS URLs are rejected with zero TCP dials.
    blocked_backend = _RecordingSyncBackend(
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\ntok!"
    )
    for bad_url in (
        "http://tsa.example.com/tsr",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/tsr",
        "https://[::ffff:127.0.0.1]/tsr",
    ):
        with patch("sentinel.utils.network.SyncBackend", return_value=blocked_backend):
            res = TSABackgroundAnchor(tsa_url=bad_url).anchor_digest_sync(digest)
        assert res == {"tsa_status": "destination_rejected", "tsa_token_b64": None}
    assert blocked_backend.dialed == []

    # 2. Public HTTPS TSA pins DNS lookup #1 (defeating DNS rebinding), preserves Host & SNI.
    gai_calls = 0

    def rebinding_gai(host, port, *args, **kwargs):
        nonlocal gai_calls
        gai_calls += 1
        if gai_calls == 1:
            return _gai_records("93.184.216.34", port)
        return _gai_records("127.0.0.1", port)

    ok_backend = _RecordingSyncBackend(
        b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\n\x30\x05\x30\x03\x02\x01\x00"
    )
    with (
        patch("socket.getaddrinfo", side_effect=rebinding_gai),
        patch("sentinel.utils.network.SyncBackend", return_value=ok_backend),
    ):
        res_ok = TSABackgroundAnchor(tsa_url="https://tsa.example.com/tsr").anchor_digest_sync(
            digest
        )
    assert res_ok["tsa_status"] == "anchored"
    assert res_ok["tsa_token_b64"]
    assert gai_calls == 1
    assert ok_backend.dialed == [("93.184.216.34", 443)]
    assert ok_backend.sni_hostnames == ["tsa.example.com"]
    assert b"Host: tsa.example.com\r\n" in ok_backend.written

    # 3. 302 redirect from TSA is explicitly rejected via reject_redirects=True.
    redirect_backend = _RecordingSyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: https://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    with (
        patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)),
        patch("sentinel.utils.network.SyncBackend", return_value=redirect_backend),
    ):
        res_redir = TSABackgroundAnchor(
            tsa_url="https://tsa.example.com/tsr"
        ).anchor_digest_sync(digest)
    assert res_redir == {"tsa_status": "destination_rejected", "tsa_token_b64": None}
    assert redirect_backend.dialed == [("93.184.216.34", 443)]


@pytest.mark.asyncio
async def test_s3_archive_probe_rejects_3xx_redirects_as_400(authed_client):
    with patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)):
        upd = await authed_client.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": "https://s3.example.com",
                "bucket_name": "sentinel-archive",
                "region_name": "us-east-1",
                "access_key_id": "KEY_REAL_2",
                "secret_access_key": "SECRET_REAL_2",
            },
        )
        assert upd.status_code == 200

    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 302 Found\r\n"
        b"Location: http://169.254.169.254/latest/meta-data/\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    with (
        patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)),
        patch("sentinel.utils.network.AnyIOBackend", return_value=redirect_backend),
    ):
        res = await authed_client.post("/api/s3-archive/test-connection?probe=true")
    assert res.status_code == 400
    assert "Redirects are forbidden" in res.json()["detail"]
    assert redirect_backend.dialed == [("93.184.216.34", 443)]


@pytest.mark.asyncio
async def test_slack_passes_reject_redirects_true_and_rejects_3xx(caplog):
    import logging

    redirect_backend = _RecordingAsyncBackend(
        b"HTTP/1.1 307 Temporary Redirect\r\n"
        b"Location: https://evil.example.com/steal\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    with (
        caplog.at_level(logging.ERROR, logger="sentinel.notifications.slack"),
        patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 443)),
        patch("sentinel.utils.network.AnyIOBackend", return_value=redirect_backend),
    ):
        ok = await send_slack_alert(
            webhook_url="https://hooks.slack.com/services/T1/B1/tok",
            text="Redirect test",
        )
    assert ok is False
    assert any("UnsafeURL" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_production_enforces_https_only_webhooks_in_api_and_delivery(
    authed_client, monkeypatch
):
    # In test/dev environment, http:// webhook creation and delivery remain allowed.
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SENTINEL_ENV", "test")
    dev_create = await authed_client.post(
        "/api/webhooks",
        json={"url": "http://hooks.example.com/dev-hook", "events": ["alert.created"]},
    )
    assert dev_create.status_code == 201

    # In production, http:// webhooks are rejected at creation time AND at delivery time.
    monkeypatch.setenv("SENTINEL_ENV", "production")
    prod_http_create = await authed_client.post(
        "/api/webhooks",
        json={"url": "http://hooks.example.com/prod-hook", "events": ["alert.created"]},
    )
    assert prod_http_create.status_code == 400
    assert "https" in prod_http_create.json()["detail"].lower()

    # HTTPS webhooks are still allowed in production.
    prod_https_create = await authed_client.post(
        "/api/webhooks",
        json={"url": "https://hooks.example.com/prod-hook", "events": ["alert.created"]},
    )
    assert prod_https_create.status_code == 201

    # Delivery-time enforcement rejects pre-existing http:// webhooks with zero network dials.
    http_webhook = SimpleNamespace(
        id=99,
        url="http://hooks.example.com/legacy-http",
        secret="unit-test-secret",
    )
    backend = _RecordingAsyncBackend(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    with (
        patch("socket.getaddrinfo", return_value=_gai_records("93.184.216.34", 80)),
        patch("sentinel.utils.network.AnyIOBackend", return_value=backend),
    ):
        ok, status_code, error = await deliver_webhook_attempt(
            http_webhook,
            event="alert.created",
            data={"alert_id": 1},
            delivery_id="deliv-prod-http",
        )
    assert (ok, status_code, error) == (False, None, "destination_rejected")
    assert backend.dialed == []

