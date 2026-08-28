"""hCaptcha token verification.

Signup is the one endpoint no rate limit can protect: an attacker rotating both a fresh
email and a fresh proxy IP per request changes every key a throttle could group on, and each
request mails a verification code to a stranger. That burns the Resend quota, draws spam
complaints that damage sender reputation permanently, and squats usernames. The only control
that works keys on something the attacker cannot rotate cheaply - proof of humanity.

hCaptcha over Cloudflare Turnstile because Turnstile has no proper native mobile SDK (WebView
workaround only) and the client is Compose Multiplatform; over device attestation because
attestation fails *closed* for whole legitimate device classes (no Play Services, GrapheneOS,
any future web client) while a challenge degrades gracefully.
"""
from __future__ import annotations

import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_VERIFY_URL = "https://api.hcaptcha.com/siteverify"
_TIMEOUT = 10.0


class CaptchaError(Exception):
    """The token was missing, malformed, already used, or rejected by hCaptcha."""


def captcha_enabled() -> bool:
    """Off until a secret is configured, so dev and tests need no network."""
    return bool(settings.HCAPTCHA_SECRET)


async def verify_captcha(token: str | None, remote_ip: str | None = None) -> None:
    """Raise CaptchaError unless hCaptcha says this token is a genuine, unused solve.

    Fails **closed** on a rejected token but **open** if hCaptcha itself is unreachable:
    an outage at their end must not take signup down for everyone, and the rate limits plus
    the per-address email caps still apply underneath.
    """
    if not captcha_enabled():
        return
    if not token:
        raise CaptchaError("Captcha required.")

    data = {"secret": settings.HCAPTCHA_SECRET, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    if settings.HCAPTCHA_SITE_KEY:
        # Binds the solve to our site key; without it a token minted for any other hCaptcha
        # customer would verify here.
        data["sitekey"] = settings.HCAPTCHA_SITE_KEY

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(_VERIFY_URL, data=data)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
        logger.warning("hCaptcha unreachable, allowing the request through: %s", exc)
        return

    if payload.get("success"):
        return

    codes = payload.get("error-codes") or []
    logger.info("hCaptcha rejected a token: %s", codes)
    # Distinguish "your challenge expired, try again" from a hard rejection, so the client
    # can silently re-challenge instead of showing the user a dead end.
    if {"invalid-or-already-seen-response", "timeout-or-duplicate"} & set(codes):
        raise CaptchaError("That challenge expired. Please try again.")
    raise CaptchaError("Captcha verification failed.")
