"""Lazy artist-photo enrichment: resolve an artist on Apple Music (by their MB Apple link,
else by a solo song's ISRC), re-host the square artwork on Cloudinary, and store the 12 colors.

The orchestration here is shared: the Celery task wraps it, and the local /dev endpoint calls
it directly (with throttle off) so it runs through the same path without the queue.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory
from app.services.cache_invalidation import purge_object
from app.core.throttle import acquire
from app.integrations.apple_music import (
    extract_apple_artist_id,
    lookup_artist_image_by_id,
    lookup_artist_image_by_isrcs,
)
from app.integrations.cloudinary_uploads import upload_remote_image
from app.models.artist import Artist
from app.models.music import Song, SongArtist
from app.utils.colors import COLOR_FIELDS, process_album_colors

_BUCKET_KEY = "ratelimit:apple"


class AppleThrottled(Exception):
    """No Apple rate-limit token available right now; retry shortly."""


@dataclass
class _Snapshot:
    mbid: str | None
    apple_music_id: str | None
    apple_music: str | None
    picture: str
    apple_artwork_src: str | None


@dataclass
class ArtistPhotoResult:
    # uploaded | unchanged | miss (artist found, no artwork) | no_source (couldn't identify)
    status: str
    artist_name: str | None = None
    picture: str | None = None
    apple_artwork_url: str | None = None
    cloudinary_colors: list[list] = field(default_factory=list)  # raw [[hex, weight], ...]
    processed_colors: dict[str, str] = field(default_factory=dict)  # the 12 adaptive colors


def artist_photo_due(checked_at: datetime | None, has_photo: bool) -> bool:
    """Misses retry on the short window; existing photos refresh on the long one."""
    if checked_at is None:
        return True
    days = settings.ARTIST_PHOTO_HIT_TTL_DAYS if has_photo else settings.ARTIST_PHOTO_MISS_TTL_DAYS
    return (datetime.now(timezone.utc) - checked_at).days >= days


async def _solo_song_isrcs(session: AsyncSession, artist_id: int) -> list[str]:
    """ISRCs of one song credited to *only* this artist (avoids picking the wrong artist)."""
    solo_song_ids = (
        select(SongArtist.song_id)
        .where(SongArtist.song_id.in_(
            select(SongArtist.song_id).where(SongArtist.artist_id == artist_id)
        ))
        .group_by(SongArtist.song_id)
        .having(func.count() == 1)
    )
    row = (await session.execute(
        select(Song.isrc, Song.isrcs)
        .where(Song.id.in_(solo_song_ids))
        .where(or_(Song.isrc.is_not(None), Song.isrcs.is_not(None)))
        .limit(1)
    )).first()
    if row is None:
        return []
    isrc, isrcs = row
    return list(isrcs) if isrcs else ([isrc] if isrc else [])


async def _maybe_acquire(throttle: bool) -> None:
    if not throttle:
        return
    rate = settings.APPLE_MUSIC_RATE_PER_SEC
    if not await acquire(_BUCKET_KEY, rate, max(rate, 1.0)):
        raise AppleThrottled()


async def resolve_artist_apple_image(
    snap: _Snapshot, solo_isrcs: list[str], *, throttle: bool
) -> dict | None:
    """Route 1: the artist's Apple id (stored, or parsed from their MB Apple link). Route 2:
    a solo song by ISRC. Returns the first match that has artwork; else an id-only match (so
    we can still store the id and negative-cache); else None."""
    found = None
    apple_id = snap.apple_music_id or extract_apple_artist_id(snap.apple_music)
    if apple_id:
        await _maybe_acquire(throttle)
        img = await lookup_artist_image_by_id(apple_id)
        if img:
            if img.get("artwork_url"):
                return img
            found = img
    if solo_isrcs:
        await _maybe_acquire(throttle)
        img = await lookup_artist_image_by_isrcs(solo_isrcs)
        if img:
            if img.get("artwork_url"):
                return img
            found = found or img
    return found


async def _set_apple_id(session: AsyncSession, artist: Artist, apple_id: str) -> None:
    """Store the resolved Apple artist id, unless another artist already claims it (unique)."""
    if artist.apple_music_id == apple_id:
        return
    clash = await session.scalar(
        select(Artist.id).where(Artist.apple_music_id == apple_id, Artist.id != artist.id)
    )
    if clash is None:
        artist.apple_music_id = apple_id


async def run_artist_photo_enrichment(
    artist_id: int, *, throttle: bool = True
) -> ArtistPhotoResult | None:
    """The full path. Returns None only if the artist doesn't exist."""
    async with async_session_factory() as session:
        artist = await session.get(Artist, artist_id)
        if artist is None:
            return None
        snap = _Snapshot(
            mbid=artist.musicbrainz_id,
            apple_music_id=artist.apple_music_id,
            apple_music=artist.apple_music,
            picture=artist.picture or "",
            apple_artwork_src=artist.apple_artwork_src,
        )
        solo_isrcs: list[str] = []
        if not (snap.apple_music_id or extract_apple_artist_id(snap.apple_music)):
            solo_isrcs = await _solo_song_isrcs(session, artist_id)

    now = datetime.now(timezone.utc)
    resolved = await resolve_artist_apple_image(snap, solo_isrcs, throttle=throttle)

    new_picture: str | None = None
    cloudinary_colors: list[list] = []
    processed: dict[str, str] = {}
    status = "no_source"
    if resolved is not None:
        status = "miss"  # found the artist, may still lack artwork
        artwork_url = resolved.get("artwork_url")
        if artwork_url:
            if artwork_url == snap.apple_artwork_src and snap.picture:
                status = "unchanged"
            elif snap.mbid:
                public_id = f"{settings.ARTIST_PHOTO_FOLDER}/mb_{snap.mbid}"
                uploaded = await upload_remote_image(artwork_url, public_id)
                if uploaded:
                    new_picture, cloudinary_colors = uploaded
                    processed = process_album_colors(cloudinary_colors)
                    status = "uploaded"

    display_picture: str | None = None
    display_colors: dict[str, str] = {}
    async with async_session_factory() as session:
        async with session.begin():
            artist = await session.get(Artist, artist_id)
            if artist is None:
                return None
            artist.artist_photo_checked_at = now
            if resolved and resolved.get("id"):
                await _set_apple_id(session, artist, resolved["id"])
            if new_picture:
                artist.picture = new_picture
                artist.apple_artwork_src = resolved["artwork_url"]
                for fname, value in processed.items():
                    setattr(artist, fname, value)
                display_picture, display_colors = new_picture, processed
            else:
                display_picture = artist.picture or None
                display_colors = {f: getattr(artist, f) for f in COLOR_FIELDS}

    if new_picture:
        # The artist page cached without a photo; drop it so the new one shows now.
        await purge_object("artists", artist_id)

    return ArtistPhotoResult(
        status=status,
        artist_name=(resolved.get("name") if resolved else None),
        picture=display_picture,
        apple_artwork_url=(resolved.get("artwork_url") if resolved else None),
        cloudinary_colors=cloudinary_colors,
        processed_colors=display_colors,
    )
