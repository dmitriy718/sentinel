"""Email notification channel via SMTP with HTML template support."""

from __future__ import annotations

import logging
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr

import aiosmtplib

from sentinel.notifications.media import resolve_attachment
from sentinel.utils.network import UnsafeURL, validate_smtp_destination

logger = logging.getLogger("sentinel.notifications.email")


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
) -> bool:
    """Send an alert email with HTML body and optional inline thumbnail.

    Args:
        to_email: Recipient email address.
        subject: Email subject line.
        body_text: Plain text fallback body.
        smtp_host: SMTP server hostname.
        smtp_port: SMTP server port.
        smtp_user: SMTP username.
        smtp_password: SMTP password.
        from_email: Sender address (defaults to smtp_user).
        thumbnail_path: Path to thumbnail image for inline embedding.
        body_html: HTML body (if None, uses body_text as plain text only).
        use_tls: Whether to use TLS.

    Returns:
        True if sent successfully, False otherwise.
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
    thumbnail = resolve_attachment(
        thumbnail_path,
        max_bytes=5 * 1024 * 1024,
        suffixes={".jpg", ".jpeg", ".png", ".webp"},
    )
    if thumbnail:
        with thumbnail.open("rb") as f:
            img = MIMEImage(f.read())
            img.add_header("Content-ID", "<alert-thumbnail>")
            img.add_header("Content-Disposition", "inline", filename="alert.jpg")
            msg.attach(img)

    try:
        await validate_smtp_destination(smtp_host, smtp_port)
    except UnsafeURL as exc:
        logger.error("Email SMTP destination rejected: %s", exc)
        return False

    try:
        implicit_tls = use_tls and smtp_port == 465
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=smtp_port,
            username=smtp_user,
            password=smtp_password,
            use_tls=implicit_tls,
            start_tls=use_tls and not implicit_tls,
            timeout=15,
        )
        logger.info("Email sent to configured recipient")
        return True
    except Exception as exc:
        logger.error("Email send failed: %s", exc)
        return False
