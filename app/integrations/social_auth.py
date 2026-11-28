"""Verify Google / Apple ID tokens server-side against each provider's JWKS.

The client sends the ID token from its native sign-in; we check signature,
audience (our client IDs) and issuer, then trust the token's stable `sub`.
"""
from __future__ import annotations

import hashlib
import hmac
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
    audience: str = ""     # the client id the token was issued to (Apple's code is bound to it)
    nonce: str | None = None  # the `nonce` claim: sha256 hex of the app's one-time value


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
        audience=str(claims.get("aud", "")),
        nonce=claims.get("nonce"),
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
        audience=str(claims.get("aud", "")),
        nonce=claims.get("nonce"),
    )


# One-time nonce (audit D11). The app makes a random value per sign-in, gives its SHA-256 to
# Google/Apple (who copy it into the token's `nonce` claim) and sends us the raw value. A
# token copied off a device or out of a log is useless without that raw value, and each one
# works once.

_NONCE_TTL = 3600  # a Google ID token lives an hour; Apple's ten minutes


def nonce_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def check_nonce(identity: SocialIdentity, raw_nonce: str | None) -> None:
    from app.core import redis as core_redis

    if raw_nonce:
        expected = nonce_hash(raw_nonce)
        if not identity.nonce or not hmac.compare_digest(identity.nonce, expected):
            raise SocialAuthError("Sign-in token doesn't match this request")
        fresh = await core_redis.redis.set(f"socialnonce:{expected}", 1, ex=_NONCE_TTL, nx=True)
        if not fresh:
            raise SocialAuthError("This sign-in was already used")
        return
    if identity.nonce:
        # The token was issued with a nonce, so the request must carry it.
        raise SocialAuthError("Sign-in token doesn't match this request")
    if settings.SOCIAL_NONCE_REQUIRED:
        raise SocialAuthError("Please update the app to sign in")
    # App builds from before 2026-11 send no nonce; allowed until SOCIAL_NONCE_REQUIRED.
