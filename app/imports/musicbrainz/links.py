"""Bucket MusicBrainz URL relationships into our streaming/social columns by domain."""
from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlparse

# (domain suffix, our column). Matched when host == suffix or host endswith "." + suffix.
_STREAMING_DOMAINS: list[tuple[str, str]] = [
    ("open.spotify.com", "spotify"),
    ("spotify.com", "spotify"),
    ("music.apple.com", "apple_music"),
    ("itunes.apple.com", "apple_music"),
    ("music.youtube.com", "youtube_music"),
    ("tidal.com", "tidal"),
    ("deezer.com", "deezer"),
    ("soundcloud.com", "soundcloud"),
    ("bandcamp.com", "bandcamp"),
]

_ARTIST_SOCIAL_DOMAINS: list[tuple[str, str]] = [
    ("instagram.com", "instagram"),
    ("facebook.com", "facebook"),
    ("fb.com", "facebook"),
    ("twitter.com", "twitter"),
    ("x.com", "twitter"),
    ("tiktok.com", "tiktok"),
    ("youtube.com", "youtube_channel"),
    ("youtu.be", "youtube_channel"),
]

LinkRows = Iterable[tuple[str | None, str | None]]  # (url, link_type_name)


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _match(host: str, table: list[tuple[str, str]]) -> str | None:
    for domain, field in table:
        if host == domain or host.endswith("." + domain):
            return field
    return None


def classify_music_links(rows: LinkRows) -> dict[str, str]:
    """For releases/recordings: keep only streaming-service URLs. First match wins."""
    out: dict[str, str] = {}
    for url, _link_type in rows:
        if not url:
            continue
        field = _match(_host(url), _STREAMING_DOMAINS)
        if field and field not in out:
            out[field] = url
    return out


def classify_artist_links(rows: LinkRows) -> dict[str, str]:
    """For artists: streaming + socials + official homepage. First match wins."""
    out: dict[str, str] = {}
    for url, link_type in rows:
        if not url:
            continue
        host = _host(url)
        field = _match(host, _STREAMING_DOMAINS) or _match(host, _ARTIST_SOCIAL_DOMAINS)
        if field is None and link_type and link_type.lower() == "official homepage":
            field = "website"
        if field and field not in out:
            out[field] = url
    return out
