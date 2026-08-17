"""YouTube import helpers.

We never store YouTube's data: the video id is the only thing kept (allowed forever),
thumbnails are hot-linked from Google, and colors are extracted transiently from the
thumbnail with ColourThief (no Cloudinary, no quota). Metadata (title/date/duration) is
fetched once for the import preview and passed back by the client on create.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re

import httpx

from app.core.config import settings
from app.utils.colors import colors_from_rgb_palette, process_album_colors

logger = logging.getLogger(__name__)

_VIDEOS_API = "https://www.googleapis.com/youtube/v3/videos"
_THUMB_URL = "https://img.youtube.com/vi/{vid}/{size}.jpg"
_ISO_DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


class YoutubeError(Exception):
    """Invalid URL, video not found, or the Data API quota is exhausted."""


def extract_video_id(url: str) -> str:
    """Pull the 11-char video id out of any standard YouTube URL."""
    for pattern in (
        r"[?&]v=([0-9A-Za-z_-]{11})",
        r"youtu\.be/([0-9A-Za-z_-]{11})",
        r"/(?:embed|shorts|live)/([0-9A-Za-z_-]{11})",
    ):
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    raise YoutubeError("That doesn't look like a valid YouTube video link.")


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def thumbnail_url(video_id: str, size: str = "hqdefault") -> str:
    return _THUMB_URL.format(vid=video_id, size=size)


def _duration_to_ms(iso: str) -> int:
    m = _ISO_DURATION.fullmatch(iso or "")
    if not m:
        return 0
    h, mins, s = (int(x) if x else 0 for x in m.groups())
    return ((h * 3600) + (mins * 60) + s) * 1000


async def fetch_video_metadata(video_id: str) -> dict:
    """Fetch the import-preview metadata (1 quota unit). Not persisted as-is - the client
    edits the title and passes the values back on create."""
    if not settings.YOUTUBE_API_KEY:
        raise YoutubeError("YouTube import is not configured.")
    params = {
        "part": "snippet,contentDetails,statistics",
        "id": video_id,
        "key": settings.YOUTUBE_API_KEY,
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.get(_VIDEOS_API, params=params)
        except httpx.RequestError as exc:
            raise YoutubeError(f"Could not reach YouTube: {exc}") from exc
    if resp.status_code == 403:
        raise YoutubeError("YouTube API quota reached; try again later.")
    if not resp.is_success:
        raise YoutubeError(f"YouTube API error (HTTP {resp.status_code}).")
    items = resp.json().get("items") or []
    if not items:
        raise YoutubeError("Video not found (it may be private or deleted).")
    snippet = items[0].get("snippet", {})
    details = items[0].get("contentDetails", {})
    stats = items[0].get("statistics", {})
    views = stats.get("viewCount")
    return {
        "youtube_id": video_id,
        "youtube_url": watch_url(video_id),
        "title": snippet.get("title", ""),
        "channel_name": snippet.get("channelTitle", ""),  # preview only; never stored
        "release_date": (snippet.get("publishedAt") or "")[:10],  # YYYY-MM-DD
        "duration_ms": _duration_to_ms(details.get("duration", "")),
        "thumbnail_url": thumbnail_url(video_id),
        # preview only; hidden counts come back absent
        "view_count": int(views) if views is not None else None,
    }


def _palette_from_bytes(data: bytes) -> dict[str, str]:
    try:
        from colorthief import ColorThief

        palette = ColorThief(io.BytesIO(data)).get_palette(color_count=6, quality=10)
        return colors_from_rgb_palette(palette)
    except Exception as exc:  # malformed image, tiny thumbnail, etc. -> neutral defaults
        logger.warning("thumbnail color extraction failed: %s", exc)
        return process_album_colors([])


async def extract_thumbnail_colors(video_id: str) -> dict[str, str]:
    """Download the small thumbnail, extract the 12 adaptive colors, discard the image.
    Hot-linking the thumbnail image is not a Data API call (no quota). Never raises -
    returns neutral defaults on any failure."""
    url = thumbnail_url(video_id, "mqdefault")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url)
        if not resp.is_success:
            return process_album_colors([])
        return await asyncio.to_thread(_palette_from_bytes, resp.content)
    except httpx.RequestError as exc:
        logger.warning("thumbnail download failed for %s: %s", video_id, exc)
        return process_album_colors([])
