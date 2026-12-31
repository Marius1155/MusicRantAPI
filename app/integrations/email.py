"""Transactional email behind a thin provider interface (default Resend).

Switch providers with EMAIL_PROVIDER + its key; call sites don't change. With no
provider configured we just log the message, so signup works in local dev.
"""
from __future__ import annotations

import base64
import logging
from functools import lru_cache
from pathlib import Path

import httpx

from app.core.config import settings
from app.integrations.email_templates import (
    EMAIL_HEADER_CID,
    security_alert_email,
    staff_alert_email,
    trial_ending_email,
    verification_email,
)

logger = logging.getLogger(__name__)

_RESEND_ENDPOINT = "https://api.resend.com/emails"
_SENDGRID_ENDPOINT = "https://api.sendgrid.com/v3/mail/send"


_HEADER_IMAGE = Path(__file__).resolve().parent.parent / "assets" / "email_header.jpg"


@lru_cache(maxsize=1)
def _header_image() -> str:
    """The header image as base64, sent inside every email so nothing loads from the web."""
    return base64.b64encode(_HEADER_IMAGE.read_bytes()).decode()


class EmailSendError(Exception):
    """Raised when the provider rejects the message (caller may surface a 5xx)."""


async def send_verification_email(to_email: str, code: str) -> None:
    """Send the 6-digit signup verification code."""
    subject, html, text = verification_email(code, settings.EMAIL_CODE_TTL_MIN)
    await _send(to_email, subject, html, text)


async def send_security_alert_email(to_email: str, title: str, detail: str) -> None:
    """Notify the account's old address of a sensitive change (takeover tripwire)."""
    subject, html, text = security_alert_email(title, detail)
    await _send(to_email, subject, html, text)


async def send_staff_alert_email(title: str, detail: str) -> None:
    """Email STAFF_ALERT_EMAIL; best-effort, a failure is logged."""
    if not settings.STAFF_ALERT_EMAIL:
        return
    subject, html, text = staff_alert_email(title, detail)
    try:
        await _send(settings.STAFF_ALERT_EMAIL, subject, html, text)
    except Exception:
        logger.warning("staff alert email failed: %s", title, exc_info=True)


async def send_trial_ending_email(to_email: str, days_left: int) -> None:
    """Remind a trialing user their DEAFENING free trial is about to end."""
    subject, html, text = trial_ending_email(days_left)
    await _send(to_email, subject, html, text)


async def _send(to_email: str, subject: str, html: str, text: str) -> None:
    provider = settings.EMAIL_PROVIDER.lower()
    if provider == "resend" and settings.RESEND_API_KEY:
        await _send_resend(to_email, subject, html, text)
    elif provider == "sendgrid" and settings.SENDGRID_API_KEY:
        await _send_sendgrid(to_email, subject, html, text)
    else:
        # no provider configured: log it so dev still works
        logger.warning("EMAIL[console] to=%s subject=%r\n%s", to_email, subject, text)


async def _send_resend(to_email: str, subject: str, html: str, text: str) -> None:
    payload = {
        "from": settings.EMAIL_FROM,
        "to": [to_email],
        "subject": subject,
        "html": html,
        "text": text,
        "attachments": [{
            "filename": _HEADER_IMAGE.name,
            "content": _header_image(),
            "content_id": EMAIL_HEADER_CID,
        }],
    }
    headers = {"Authorization": f"Bearer {settings.RESEND_API_KEY}"}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(_RESEND_ENDPOINT, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("EMAIL_SEND_FAILED provider=resend status=network: %s", exc)
        raise EmailSendError("Email provider unreachable") from exc
    if not resp.is_success:
        # EMAIL_SEND_FAILED / EMAIL_SENT: alarm markers (M22, infra/ALARMS.md).
        logger.error("EMAIL_SEND_FAILED provider=resend status=%d: %.300s", resp.status_code, resp.text)
        raise EmailSendError("Email provider rejected the message")
    logger.info("EMAIL_SENT provider=resend")


async def _send_sendgrid(to_email: str, subject: str, html: str, text: str) -> None:
    name, addr = _parse_from(settings.EMAIL_FROM)
    payload = {
        "personalizations": [{"to": [{"email": to_email}]}],
        "from": {"email": addr, "name": name},
        "subject": subject,
        "content": [
            {"type": "text/plain", "value": text},
            {"type": "text/html", "value": html},
        ],
        "attachments": [{
            "filename": _HEADER_IMAGE.name,
            "content": _header_image(),
            "type": "image/jpeg",
            "disposition": "inline",
            "content_id": EMAIL_HEADER_CID,
        }],
    }
    headers = {"Authorization": f"Bearer {settings.SENDGRID_API_KEY}"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(_SENDGRID_ENDPOINT, json=payload, headers=headers)
    if not resp.is_success:
        logger.error("SendGrid send failed %d: %.300s", resp.status_code, resp.text)
        raise EmailSendError("Email provider rejected the message")


def _parse_from(value: str) -> tuple[str, str]:
    """Split 'Name <addr@x>' into (name, addr); tolerate a bare address."""
    if "<" in value and ">" in value:
        name, _, rest = value.partition("<")
        return name.strip(), rest.rstrip(">").strip()
    return "", value.strip()
