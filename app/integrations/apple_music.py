"""Apple Music catalog lookups (song by ISRC, album by UPC) with a cached ES256 token."""
from __future__ import annotations

import logging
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
