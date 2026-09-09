"""Regenerate-on-miss for renditions (MEDIA_S3_PLAN.md 3.6).

CloudFront serves renditions straight from S3. When one is missing it fails over to this
route, which generates it, writes it back, and returns the bytes; every later request for
that key hits S3 directly. Reached only through CloudFront's origin group, so it must prove
that: the distribution sends a shared secret no one else has.

The key is validated against the role's legal rungs before anything is generated. Without
that this would be an open resize endpoint, which is the abuse surface every dynamic image
service has to close.
"""
from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Header, HTTPException, Response, status

from app.core.config import settings
from app.integrations import s3_media
from app.services.renditions import ImageRejected, Rendition, render_one

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/media", tags=["internal"], include_in_schema=False)

_KEY_RE = re.compile(r"^(?P<prefix>[A-Za-z0-9._/-]+)/v(?P<version>\d+)/w(?P<width>\d+)\.webp$")

CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}


def _authorize(secret: str | None) -> None:
    configured = settings.MEDIA_FALLBACK_SECRET
    if not configured:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    if not secret or not _constant_time_equals(secret, configured):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")


def _constant_time_equals(a: str, b: str) -> bool:
    import hmac

    return hmac.compare_digest(a, b)


@router.get("/{key:path}")
async def regenerate(key: str, x_media_fallback: str | None = Header(default=None)):
    """Generate a missing rendition, persist it, and return it."""
    _authorize(x_media_fallback)

    match = _KEY_RE.match(key)
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    prefix, version, width = match["prefix"], int(match["version"]), int(match["width"])

    role = s3_media.role_for_prefix(prefix)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")

    try:
        source = await s3_media.largest_existing(prefix, version)
    except s3_media.MediaError as exc:
        logger.warning("regenerate %s: %s", key, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Storage unavailable.") from exc
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")

    ceiling, data = source
    if width > ceiling:
        # Never upscale past what we actually hold; the client should not have asked.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")

    try:
        rendition = render_one(data, role, width)
    except ImageRejected:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found") from None

    try:
        await s3_media.store_rendition(prefix, version, Rendition(width=width, data=rendition))
    except s3_media.MediaError as exc:
        # Serving it still beats failing; the next request simply regenerates again.
        logger.warning("could not persist regenerated %s: %s", key, exc)

    logger.info("regenerated %s from w%d", key, ceiling)
    return Response(content=rendition, media_type="image/webp", headers=CACHE_HEADERS)
