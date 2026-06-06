"""Fetch a release group's front cover from Cover Art Archive and upload it to Cloudinary."""
from __future__ import annotations

import hashlib
import logging
import time

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# scaled CAA rendition; the original can exceed Cloudinary's 10MB upload limit (size is config)
_CAA_URL = "https://coverartarchive.org/release-group/{mbid}/front-{size}"
_CLOUDINARY_UPLOAD_URL = "https://api.cloudinary.com/v1_1/{cloud}/image/upload"


class CoverUploadError(Exception):
    """Transient cover-upload failure (network / 5xx / 429) worth retrying."""


async def upload_release_group_cover(
    release_group_mbid: str,
) -> tuple[str, list[list]] | None:
    """
    Upload a release group's cover to Cloudinary (which fetches it from CAA directly).

    Returns (url, colors) on success, None on a terminal miss/4xx, and raises
    CoverUploadError on a transient failure so the caller can retry.
    """
    if not settings.CLOUDINARY_CLOUD_NAME:
        logger.debug("Cloudinary not configured; skipping cover for %s", release_group_mbid)
        return None

    source_url = _CAA_URL.format(mbid=release_group_mbid, size=settings.CAA_FRONT_SIZE)
    # stable id so re-runs overwrite the same asset instead of duplicating
    public_id = f"album_covers/rg_{release_group_mbid}"

    params: dict[str, str] = {
        "colors": "true",
        "public_id": public_id,
        "timestamp": str(int(time.time())),
    }
    # signed upload: HMAC-SHA1 over the sorted params + the api secret
    to_sign = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    signature = hashlib.sha1((to_sign + settings.CLOUDINARY_API_SECRET).encode()).hexdigest()

    form_data = {
        **params,
        "file": source_url,
        "api_key": settings.CLOUDINARY_API_KEY,
        "signature": signature,
    }
    upload_url = _CLOUDINARY_UPLOAD_URL.format(cloud=settings.CLOUDINARY_CLOUD_NAME)

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        try:
            resp = await client.post(upload_url, data=form_data)
        except httpx.RequestError as exc:
            raise CoverUploadError(f"network error for {release_group_mbid}: {exc}") from exc

    if resp.status_code == 404:
        return None  # no cover for this release group
    if resp.status_code == 429 or resp.status_code >= 500:
        raise CoverUploadError(f"HTTP {resp.status_code} for {release_group_mbid}")
    if not resp.is_success:
        # other 4xx (e.g. 400 file too large) - retrying won't help
        logger.warning("Cover upload failed for %s: HTTP %d - %.200s",
                       release_group_mbid, resp.status_code, resp.text)
        return None

    data = resp.json()
    cloudinary_url = data.get("secure_url", "")
    colors = data.get("colors", [])
    if not cloudinary_url:
        logger.warning("Cloudinary response missing secure_url for %s", release_group_mbid)
        return None
    return cloudinary_url, colors
