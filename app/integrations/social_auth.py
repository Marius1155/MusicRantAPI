"""Verify Google / Apple ID tokens server-side against each provider's JWKS.

The client sends the ID token from its native sign-in; we check signature,
audience (our client IDs) and issuer, then trust the token's stable `sub`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import jwt
from jwt import PyJWKClient
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

logger = logging.getLogger(__name__)

GOOGLE_JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}

APPLE_JWKS_URI = "https://appleid.apple.com/auth/keys"
APPLE_ISSUER = "https://appleid.apple.com"

# PyJWKClient caches fetched signing keys internally; reuse one per provider.
_google_jwks = PyJWKClient(GOOGLE_JWKS_URI)
_apple_jwks = PyJWKClient(APPLE_JWKS_URI)


class SocialAuthError(Exception):
    """Token failed verification (bad signature, audience, issuer, or expiry)."""


@dataclass
class SocialIdentity:
    provider: str          # "google" | "apple"
    sub: str               # stable subject ID from the provider
    email: str | None
    email_verified: bool
    name: str | None       # Google only; Apple sends the name out-of-band


def _client_ids(raw: str) -> list[str]:
    return [c.strip() for c in raw.split(",") if c.strip()]


def _decode(token: str, jwks: PyJWKClient, audiences: list[str]) -> dict:
    """Synchronous verify (signature + aud + exp). Run via run_in_threadpool."""
    try:
        signing_key = jwks.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=audiences,
            options={"require": ["exp", "iss", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise SocialAuthError(f"Invalid token: {exc}") from exc


async def verify_google_token(id_token: str) -> SocialIdentity:
    audiences = _client_ids(settings.GOOGLE_CLIENT_IDS)
    if not audiences:
        raise SocialAuthError("Google sign-in is not configured")
    claims = await run_in_threadpool(_decode, id_token, _google_jwks, audiences)
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise SocialAuthError("Untrusted Google token issuer")
    email = (claims.get("email") or "").lower() or None
    return SocialIdentity(
        provider="google",
        sub=claims["sub"],
        email=email,
        email_verified=bool(claims.get("email_verified")),
        name=claims.get("name"),
    )


async def verify_apple_token(identity_token: str) -> SocialIdentity:
    audiences = _client_ids(settings.APPLE_CLIENT_IDS)
    if not audiences:
        raise SocialAuthError("Apple sign-in is not configured")
    claims = await run_in_threadpool(_decode, identity_token, _apple_jwks, audiences)
    if claims.get("iss") != APPLE_ISSUER:
        raise SocialAuthError("Untrusted Apple token issuer")
    email = (claims.get("email") or "").lower() or None
    # Apple sends email_verified as the string "true"/"false" (or bool).
    raw_verified = claims.get("email_verified")
    email_verified = raw_verified in (True, "true")
    return SocialIdentity(
        provider="apple",
        sub=claims["sub"],
        email=email,
        email_verified=email_verified,
        name=None,  # Apple only provides the name once, in the client callback
    )
