"""Apple Music catalog lookups (song by ISRC, album by UPC, artist image) with a cached ES256 token."""
from __future__ import annotations

import logging
import re
import time

import httpx
import jwt

from app.core.config import settings

logger = logging.getLogger(__name__)

_API_BASE = "https://api.music.apple.com/v1/catalog"
_USER_AGENT = "MusicRANT/1.0 (marius-gabriel.budai@musicrant.app)"

# Cached developer token: (token, expires_at_epoch)
_token_cache: tuple[str, float] | None = None
_TOKEN_REFRESH_BUFFER = 24 * 3600  # refresh a day before expiry


class AppleRateLimited(Exception):
    """Raised on HTTP 429 so the caller can back off and retry."""


def _storefronts() -> list[str]:
    return [s.strip().lower() for s in settings.APPLE_MUSIC_STOREFRONTS.split(",") if s.strip()]


def get_developer_token() -> str:
    """Return a cached ES256 developer token, regenerating before it expires."""
    global _token_cache
    now = time.time()
    if _token_cache and _token_cache[1] - _TOKEN_REFRESH_BUFFER > now:
        return _token_cache[0]

    ttl = settings.APPLE_MUSIC_TOKEN_TTL_DAYS * 24 * 3600
    exp = now + ttl
    # Env-stored PEMs often arrive with escaped newlines.
    private_key = settings.APPLE_MUSIC_PRIVATE_KEY.replace("\\n", "\n")
    token = jwt.encode(
        {"iss": settings.APPLE_MUSIC_TEAM_ID, "iat": int(now), "exp": int(exp)},
        private_key,
        algorithm="ES256",
        headers={"kid": settings.APPLE_MUSIC_KEY_ID, "alg": "ES256"},
    )
    _token_cache = (token, exp)
    return token


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_developer_token()}", "User-Agent": _USER_AGENT}


async def _get(client: httpx.AsyncClient, path: str, params: dict) -> dict | None:
    """GET a catalog endpoint; None if not found, raise AppleRateLimited on 429."""
    resp = await client.get(f"{_API_BASE}{path}", params=params, headers=_headers())
    if resp.status_code == 429:
        raise AppleRateLimited()
    if resp.status_code == 404:
        return None
    if not resp.is_success:
        logger.warning("Apple Music %s -> HTTP %d: %.200s", path, resp.status_code, resp.text)
        return None
    return resp.json()


async def lookup_song_by_isrcs(isrcs: list[str]) -> dict | None:
    """Find a song by any of its ISRCs across storefronts. Returns {id,url,preview,storefront} or None."""
    if not isrcs or not settings.APPLE_MUSIC_KEY_ID:
        return None
    filter_value = ",".join(isrcs)
    async with httpx.AsyncClient(timeout=20.0) as client:
        for storefront in _storefronts():
            data = await _get(
                client,
                f"/{storefront}/songs",
                {"filter[isrc]": filter_value, "limit": 1},
            )
            song = _first(data)
            if song:
                attrs = song.get("attributes", {})
                previews = attrs.get("previews") or []
                return {
                    "id": song.get("id", ""),
                    "url": attrs.get("url", ""),
                    "preview": (previews[0].get("url", "") if previews else ""),
                    "storefront": storefront,
                }
    return None


async def lookup_album_by_upc(barcode: str) -> dict | None:
    """Find an album by UPC/barcode across storefronts. Returns {"id", "url"} or None."""
    if not barcode or not settings.APPLE_MUSIC_KEY_ID:
        return None
    async with httpx.AsyncClient(timeout=20.0) as client:
        for storefront in _storefronts():
            data = await _get(
                client,
                f"/{storefront}/albums",
                {"filter[upc]": barcode, "limit": 1},
            )
            album = _first(data)
            if album:
                attrs = album.get("attributes", {})
                return {"id": album.get("id", ""), "url": attrs.get("url", "")}
    return None


def _first(data: dict | None) -> dict | None:
    if not data:
        return None
    items = data.get("data") or []
    return items[0] if items else None


# Artist images

# Matches the numeric id at the tail of a music.apple.com / itunes.apple.com *artist* URL
# (with or without a name slug, and the iTunes "id" prefix). Only artist URLs match, so we
# never mistake an album/song link for an artist.
_APPLE_ARTIST_RE = re.compile(r"(?:music|itunes)\.apple\.com/[^/]+/artist/(?:[^/]+/)?(?:id)?(\d+)")


def extract_apple_artist_id(url: str | None) -> str | None:
    """Pull the Apple artist id out of a MusicBrainz-supplied Apple Music artist URL."""
    if not url:
        return None
    m = _APPLE_ARTIST_RE.search(url)
    return m.group(1) if m else None


def _artwork_url(artwork: dict, size: int | None = None) -> str:
    """Fill Apple's {w}x{h} artwork template at a square size, not upscaling past the source."""
    template = artwork.get("url")
    if not template:
        return ""
    size = size or settings.ARTIST_PHOTO_SIZE
    w = min(size, artwork.get("width") or size)
    h = min(size, artwork.get("height") or size)
    return (
        template.replace("{w}", str(w)).replace("{h}", str(h))
        .replace("{c}", "cc").replace("{f}", "jpg")  # crop/format placeholders, if present
    )


def _artist_image_payload(artist: dict) -> dict:
    attrs = artist.get("attributes", {})
    return {
        "id": artist.get("id", ""),
        "name": attrs.get("name", ""),
        "url": attrs.get("url", ""),
        "artwork_url": _artwork_url(attrs.get("artwork") or {}),
    }


async def _get_artist_payload(
    client: httpx.AsyncClient, storefront: str, apple_artist_id: str
) -> dict | None:
    artist = _first(await _get(client, f"/{storefront}/artists/{apple_artist_id}", {}))
    return _artist_image_payload(artist) if artist else None


async def lookup_artist_image_by_id(apple_artist_id: str) -> dict | None:
    """Fetch an Apple artist by id across storefronts. Returns {id,name,url,artwork_url} or None
    (artwork_url may be "" if the artist has no image)."""
    if not apple_artist_id or not settings.APPLE_MUSIC_KEY_ID:
        return None
    async with httpx.AsyncClient(timeout=20.0) as client:
        for storefront in _storefronts():
            payload = await _get_artist_payload(client, storefront, apple_artist_id)
            if payload:
                return payload
    return None


def _primary_artist_id(song: dict) -> str | None:
    """The first-credited (primary) artist's id from a song's artist relationship."""
    refs = ((song.get("relationships") or {}).get("artists") or {}).get("data") or []
    return refs[0].get("id") if refs else None


async def lookup_artist_image_by_isrcs(isrcs: list[str]) -> dict | None:
    """Resolve an artist (and image) from one of their songs by ISRC: find the song, read its
    primary artist's id from the relationship, then fetch that artist for the artwork. (Apple
    doesn't reliably inline the artist via include=artists, so we fetch it by id.)"""
    if not isrcs or not settings.APPLE_MUSIC_KEY_ID:
        return None
    filter_value = ",".join(isrcs)
    found = None
    async with httpx.AsyncClient(timeout=20.0) as client:
        for storefront in _storefronts():
            data = await _get(
                client,
                f"/{storefront}/songs",
                {"filter[isrc]": filter_value, "include": "artists", "limit": 1},
            )
            song = _first(data)
            if not song:
                continue
            primary_id = _primary_artist_id(song)
            if not primary_id:
                continue
            payload = await _get_artist_payload(client, storefront, primary_id)
            if payload and payload.get("artwork_url"):
                return payload
            found = found or payload
    return found
