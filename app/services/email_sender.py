"""SMTP send wrapper. Swap providers (Gmail → SendGrid → SES) by changing
this file alone. Currently configured for Gmail SMTP on port 587 + STARTTLS."""

from __future__ import annotations

import logging
from email.message import EmailMessage
from email.utils import make_msgid

import aiosmtplib

from app.config import get_settings


logger = logging.getLogger(__name__)


class EmailSendError(Exception):
    pass


async def send_rfp_email(*, to_email: str, subject: str, body: str) -> str:
    """Send a single RFP and return the Message-ID we attached.

    Raises EmailSendError on any failure. The caller persists the returned
    Message-ID so a future IMAP-based reply poller can match In-Reply-To
    headers back to the originating rfp_requests row.
    """
    settings = get_settings()
    if not settings.smtp_host:
        raise EmailSendError("SMTP_HOST is not configured")
    if not settings.smtp_from_address:
        raise EmailSendError("SMTP_FROM_ADDRESS is not configured")

    # Domain part of the Message-ID is taken from the from-address so the
    # synthesized id looks at home in the mail logs (and matches what the
    # remote MTA would generate if we let it).
    domain = settings.smtp_from_address.split("@", 1)[-1] or None
    message_id = make_msgid(domain=domain)

    msg = EmailMessage()
    msg["Message-ID"] = message_id
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from_address
    # Reply-To routes responses back to the restaurant Gmail account
    # regardless of how the recipient's mail client renders the From header.
    msg["Reply-To"] = settings.smtp_from_address
    msg["To"] = to_email
    msg.set_content(body)

    try:
        await aiosmtplib.send(
            msg,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_user or None,
            password=settings.smtp_password or None,
            start_tls=settings.smtp_use_tls,
        )
    except Exception as e:  # noqa: BLE001 — aiosmtplib raises a tree of types
        raise EmailSendError(f"SMTP send failed: {e}") from e

    return message_id
