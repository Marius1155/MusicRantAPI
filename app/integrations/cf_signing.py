"""CloudFront signed cookies for private DM media.

Cookies rather than signed URLs deliberately: a signed URL changes every time it is minted,
which would give the client's disk cache a new key on every view and re-download every DM
image. A cookie leaves the URL alone, so caching and the client's rendition rewriting both
keep working (MEDIA_S3_PLAN.md 6).

The scope is `dm/*` for any authenticated user, not per conversation. One asset can be
referenced from several conversations once forwarding reuses it, so a per-conversation path
policy cannot express the grant. Combined with unguessable keys this makes a leaked URL
useless without an account, which is the property worth having.
"""
from __future__ import annotations

import base64
import json
import logging
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.core.config import settings

logger = logging.getLogger(__name__)

_private_key = None


def configured() -> bool:
    return bool(settings.MEDIA_SIGNING_KEY_ID and settings.MEDIA_SIGNING_PRIVATE_KEY)


def _key():
    global _private_key
    if _private_key is None:
        _private_key = serialization.load_pem_private_key(
            settings.MEDIA_SIGNING_PRIVATE_KEY.encode(), password=None
        )
    return _private_key


def _url_safe(data: bytes) -> str:
    """CloudFront's own base64 variant: +/= are not URL safe in a cookie value."""
    return base64.b64encode(data).decode().replace("+", "-").replace("=", "_").replace("/", "~")


def signed_cookies(expires_in: int | None = None) -> dict[str, str]:
    """The three cookies a client sends to read DM media, plus how long they last."""
    if not configured():
        raise RuntimeError("media signing is not configured")
    ttl = expires_in or settings.MEDIA_SIGNING_TTL_SEC
    expiry = int(time.time()) + ttl
    resource = f"https://{settings.MEDIA_CDN_DOMAIN}/dm/*"

    policy = json.dumps({
        "Statement": [{
            "Resource": resource,
            "Condition": {"DateLessThan": {"AWS:EpochTime": expiry}},
        }]
    }, separators=(",", ":"))

    signature = _key().sign(policy.encode(), padding.PKCS1v15(), hashes.SHA1())
    return {
        "CloudFront-Policy": _url_safe(policy.encode()),
        "CloudFront-Signature": _url_safe(signature),
        "CloudFront-Key-Pair-Id": settings.MEDIA_SIGNING_KEY_ID,
    }
