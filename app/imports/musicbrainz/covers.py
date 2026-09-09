"""Fetch a release group's front cover from Cover Art Archive and store its renditions.

Cloudinary used to fetch the CAA image itself, so the bytes never touched us. On S3 we do the
download, resize and upload, which is the one place this migration made our side do more work.
"""
from __future__ import annotations

import logging

from app.core.config import settings
from app.integrations import s3_media
from app.services import media_uploads

logger = logging.getLogger(__name__)

# scaled CAA rendition rather than the original, which can be tens of megabytes
_CAA_URL = "https://coverartarchive.org/release-group/{mbid}/front-{size}"


class CoverUploadError(Exception):
    """Transient cover-upload failure (network / 5xx / 429) worth retrying."""


async def upload_release_group_cover(
    release_group_mbid: str, current_url: str | None = None
) -> tuple[str, dict[str, str]] | None:
    """Store a release group's cover and return (url, the 12 colors).

    Returns None on a terminal miss (no cover art / unusable image) and raises
    CoverUploadError on a transient failure so the caller can retry.
    """
    if not s3_media.configured():
        logger.debug("media storage not configured; skipping cover for %s", release_group_mbid)
        return None

    source_url = _CAA_URL.format(mbid=release_group_mbid, size=settings.CAA_FRONT_SIZE)
    try:
        result = await media_uploads.ingest_remote(
            role="cover",
            prefix=s3_media.cover_prefix(release_group_mbid),
            source_url=source_url,
            current_url=current_url,
        )
    except media_uploads.RemoteFetchError as exc:
        raise CoverUploadError(str(exc)) from exc

    if result is None:
        return None
    return result.url, result.colors
