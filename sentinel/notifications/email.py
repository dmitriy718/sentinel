"""Email notification channel via SMTP with HTML template support."""

from __future__ import annotations

import logging
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import aiosmtplib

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
    if thumbnail_path and Path(thumbnail_path).exists():
        with open(thumbnail_path, "rb") as f:
            img = MIMEImage(f.read())
            img.add_header("Content-ID", "<alert-thumbnail>")
            img.add_header("Content-Disposition", "inline", filename="alert.jpg")
            msg.attach(img)

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=smtp_port,
            username=smtp_user,
            password=smtp_password,
            use_tls=use_tls,
        )
        logger.info(f"Email sent to {to_email}")
        return True
    except Exception as e:
        logger.error(f"Email send failed: {e}")
        return False
