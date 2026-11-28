"""Sign in with Apple token exchange and revocation (audit D11 / D10).

Apple requires an app that offers Sign in with Apple to revoke the user's tokens when they
delete their account. Revoking needs a refresh token, which only comes from exchanging the
one-time authorization code the app receives at sign-in, so /auth/apple exchanges it and
keeps the refresh token, encrypted, on the user row.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import time

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

logger = logging.getLogger(__name__)

_TOKEN_URL = "https://appleid.apple.com/auth/token"
_REVOKE_URL = "https://appleid.apple.com/auth/revoke"
_TIMEOUT = httpx.Timeout(10.0)


def configured() -> bool:
    return bool(settings.APPLE_SIGNIN_KEY_ID and settings.APPLE_SIGNIN_PRIVATE_KEY and _team_id())


def _team_id() -> str:
    return settings.APPLE_TEAM_ID or settings.APPLE_MUSIC_TEAM_ID


def _client_secret(client_id: str) -> str:
    """The ES256 JWT Apple takes in place of a static client secret."""
    now = int(time.time())
    return jwt.encode(
        {"iss": _team_id(), "iat": now, "exp": now + 300, "aud": "https://appleid.apple.com", "sub": client_id},
        settings.APPLE_SIGNIN_PRIVATE_KEY.replace("\\n", "\n"),
        algorithm="ES256",
        headers={"kid": settings.APPLE_SIGNIN_KEY_ID},
    )


def _fernet() -> Fernet:
    # Derived from SECRET_KEY: rotating it makes stored tokens unreadable, which only means
    # those users' Apple tokens can't be revoked on deletion (logged), nothing breaks.
    key = base64.urlsafe_b64encode(hashlib.sha256(f"apple-refresh:{settings.SECRET_KEY}".encode()).digest())
    return Fernet(key)


def seal(client_id: str, refresh_token: str) -> str:
    return _fernet().encrypt(f"{client_id}\n{refresh_token}".encode()).decode()


def unseal(sealed: str) -> tuple[str, str] | None:
    try:
        client_id, _, token = _fernet().decrypt(sealed.encode()).decode().partition("\n")
    except (InvalidToken, ValueError):
        return None
    return (client_id, token) if token else None


async def exchange_code(client_id: str, code: str) -> str | None:
    """The refresh token for this sign-in, or None (unconfigured, or Apple said no)."""
    if not configured():
        return None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(_TOKEN_URL, data={
                "client_id": client_id, "client_secret": _client_secret(client_id),
                "code": code, "grant_type": "authorization_code",
            })
        if resp.status_code != 200:
            logger.warning("apple code exchange failed: %s %s", resp.status_code, resp.text[:200])
            return None
        return resp.json().get("refresh_token")
    except (httpx.HTTPError, ValueError, jwt.PyJWTError):
        logger.warning("apple code exchange failed", exc_info=True)
        return None


async def revoke(sealed: str) -> bool:
    """Revoke the stored refresh token (and the user's app authorization with it)."""
    opened = unseal(sealed)
    if opened is None or not configured():
        logger.warning("apple token revocation skipped (%s)", "unreadable token" if opened is None else "not configured")
        return False
    client_id, token = opened
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(_REVOKE_URL, data={
                "client_id": client_id, "client_secret": _client_secret(client_id),
                "token": token, "token_type_hint": "refresh_token",
            })
        if resp.status_code != 200:
            logger.warning("apple token revocation failed: %s %s", resp.status_code, resp.text[:200])
            return False
        return True
    except (httpx.HTTPError, jwt.PyJWTError):
        logger.warning("apple token revocation failed", exc_info=True)
        return False
