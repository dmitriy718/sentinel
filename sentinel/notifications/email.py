"""Email notification channel via SMTP with HTML template support and pinned-IP delivery."""

from __future__ import annotations

import asyncio
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr
import ipaddress
import logging
import socket

import aiosmtplib

from sentinel.notifications.media import resolve_attachment
from sentinel.utils.network import (
    UnsafeURL,
    _is_disallowed_public_ip,
    _parse_ip_address,
    resolve_and_validate_smtp_ips,
)

logger = logging.getLogger("sentinel.notifications.email")


def _verify_smtp_peer_ip(peer_ip: str) -> None:
    addr = _parse_ip_address(peer_ip)
    if _is_disallowed_public_ip(addr):
        raise UnsafeURL(
            f"SMTP connected peer {peer_ip} is in a private or protected network"
        )


def _verify_smtp_socket_peer(sock: socket.socket) -> None:
    peer = sock.getpeername()
    if not isinstance(peer, tuple) or not peer:
        raise UnsafeURL("SMTP socket peer address is unavailable")
    _verify_smtp_peer_ip(str(peer[0]))


async def _connect_pinned_smtp_socket(
    pinned_ips: list[str], port: int, *, timeout: float = 15.0
) -> socket.socket:
    """Connect a TCP socket directly to a validated pinned IP without re-resolving DNS."""
    loop = asyncio.get_running_loop()
    last_exc: Exception | None = None
    for ip_str in pinned_ips:
        addr = _parse_ip_address(ip_str)
        if _is_disallowed_public_ip(addr):
            raise UnsafeURL("SMTP target IP is in a private or protected network")
        family = (
            socket.AF_INET6
            if isinstance(addr, ipaddress.IPv6Address)
            else socket.AF_INET
        )
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setblocking(False)
        try:
            await asyncio.wait_for(
                loop.sock_connect(sock, (ip_str, port)),
                timeout=timeout,
            )
            _verify_smtp_socket_peer(sock)
            return sock
        except UnsafeURL:
            sock.close()
            raise
        except Exception as exc:
            sock.close()
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise UnsafeURL("SMTP hostname did not resolve to any connectable public IP")


def _verify_connected_smtp_client_peer(client: aiosmtplib.SMTP) -> None:
    """Re-verify the active SMTP transport peer IP before AUTH or DATA."""
    peer_sock = None
    try:
        peer_sock = client.get_transport_info("socket")
    except Exception:
        peer_sock = None
    if peer_sock is not None and hasattr(peer_sock, "getpeername"):
        _verify_smtp_socket_peer(peer_sock)
        return
    peername = None
    try:
        peername = client.get_transport_info("peername")
    except Exception:
        peername = None
    if isinstance(peername, tuple) and peername:
        _verify_smtp_peer_ip(str(peername[0]))
        return
    raise UnsafeURL("SMTP transport peer address could not be verified")


async def send_email_alert(
    to_email: str,
    subject: str,
    body_text: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    from_email: str | None = None,
    thumbnail_path: str | None = None,
    body_html: str | None = None,
    use_tls: bool = True,
    tenant_id: int | None = None,
) -> bool:
    """Send an alert email with HTML body and optional inline thumbnail.

    Resolves and validates SMTP destination IPs once, dials only a validated
    public IP directly (passing the original hostname for TLS SNI and
    certificate verification), and verifies the connected socket peer IP
    before transmitting credentials (AUTH) or message content (DATA).
    """
    if from_email is None:
        from_email = smtp_user
    for label, address in (("recipient", to_email), ("sender", from_email)):
        _, parsed_address = parseaddr(address)
        if (
            not parsed_address
            or "@" not in parsed_address
            or "\r" in address
            or "\n" in address
        ):
            logger.error("Email %s address is invalid", label)
            return False

    if "\r" in subject or "\n" in subject:
        logger.error("Email subject contains disallowed control characters")
        return False

    msg = MIMEMultipart("related")
    msg["From"] = from_email
    msg["To"] = to_email
    msg["Subject"] = subject

    # Create alternative part for text/html
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(body_text, "plain"))
    if body_html:
        alt.attach(MIMEText(body_html, "html"))
    msg.attach(alt)

    # Attach thumbnail as inline image
    thumbnail = (
        resolve_attachment(
            thumbnail_path,
            tenant_id=tenant_id,
            max_bytes=5 * 1024 * 1024,
            suffixes={".jpg", ".jpeg", ".png", ".webp"},
        )
        if tenant_id is not None
        else None
    )
    if thumbnail:
        image_bytes = await asyncio.to_thread(thumbnail.read_bytes)
        suffix = thumbnail.suffix.lower()
        subtype = "webp" if suffix == ".webp" else None
        img = MIMEImage(image_bytes, _subtype=subtype)
        img.add_header("Content-ID", "<alert-thumbnail>")
        img.add_header(
            "Content-Disposition",
            "inline",
            filename=f"alert{suffix or '.jpg'}",
        )
        msg.attach(img)

    try:
        clean_host, pinned_ips = await resolve_and_validate_smtp_ips(
            smtp_host, smtp_port
        )
    except UnsafeURL as exc:
        logger.error("Email SMTP destination rejected: %s", exc)
        return False

    sock: socket.socket | None = None
    client: aiosmtplib.SMTP | None = None
    try:
        sock = await _connect_pinned_smtp_socket(pinned_ips, smtp_port, timeout=15.0)
        implicit_tls = use_tls and smtp_port == 465
        client = aiosmtplib.SMTP(
            hostname=clean_host,
            sock=sock,
            use_tls=implicit_tls,
            start_tls=use_tls and not implicit_tls,
            validate_certs=True,
            timeout=15,
        )
        await client.connect()
        sock = None  # Ownership transferred to client transport
        _verify_connected_smtp_client_peer(client)
        if smtp_user:
            await client.login(smtp_user, smtp_password)
        await client.send_message(msg)
        logger.info("Email sent to configured recipient")
        return True
    except UnsafeURL as exc:
        logger.error("Email SMTP peer rejected before delivery: %s", exc)
        return False
    except Exception as exc:
        logger.error("Email send failed: %s", type(exc).__name__)
        return False
    finally:
        if client is not None:
            try:
                if client.is_connected:
                    await client.quit()
            except Exception:
                client.close()
            else:
                client.close()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
