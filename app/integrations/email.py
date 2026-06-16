"""Transactional email behind a thin provider interface (default Resend).

Switch providers with EMAIL_PROVIDER + its key; call sites don't change. With no
provider configured we just log the message, so signup works in local dev.
"""
from __future__ import annotations

import logging

import httpx

from app.core.config import settings
from app.integrations.email_templates import (
    security_alert_email,
    trial_ending_email,
    verification_email,
)

logger = logging.getLogger(__name__)

_RESEND_ENDPOINT = "https://api.resend.com/emails"
_SENDGRID_ENDPOINT = "https://api.sendgrid.com/v3/mail/send"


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
    }
    headers = {"Authorization": f"Bearer {settings.RESEND_API_KEY}"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(_RESEND_ENDPOINT, json=payload, headers=headers)
    if not resp.is_success:
        logger.error("Resend send failed %d: %.300s", resp.status_code, resp.text)
        raise EmailSendError("Email provider rejected the message")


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
