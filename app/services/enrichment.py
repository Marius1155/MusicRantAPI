"""Fire the lazy enrichment tasks when a catalog entity surfaces - in search, on a card, or
on a detail view. Each enqueue helper is gated by the entity's *_checked_at + a TTL, so
calling these on every surface is cheap: the Celery task is only queued when something is
actually due, and after it runs nothing re-fires for the TTL window.

These run on read paths, so enqueue failures are swallowed - a broker hiccup must never break
a search or a page load.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.workers.apple_tasks import enqueue_album_enrichment, enqueue_song_enrichment
from app.workers.artist_photo_tasks import enqueue_artist_photo
from app.workers.cover_tasks import enqueue_cover_upload

logger = logging.getLogger(__name__)


def _safe(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception:  # never let an enrichment enqueue break a read
        logger.warning("enrichment enqueue failed", exc_info=True)


def trigger_artist(artist) -> None:
    _safe(enqueue_artist_photo, artist.id, artist.artist_photo_checked_at, has_photo=bool(artist.picture))


def trigger_artists(artists) -> None:
    for a in artists:
        trigger_artist(a)


def trigger_project(project) -> None:
    _safe(enqueue_cover_upload, project.id, project.cover_checked_at)       # Cover Art Archive
    _safe(enqueue_album_enrichment, project.id, project.apple_checked_at)   # Apple links/preview


def trigger_projects(projects) -> None:
    for p in projects:
        trigger_project(p)


def trigger_song(song) -> None:
    _safe(enqueue_song_enrichment, song.id, song.apple_checked_at)          # Apple preview/link


def trigger_songs(songs) -> None:
    for s in songs:
        trigger_song(s)


async def trigger_artists_by_id(db: AsyncSession, artist_ids) -> None:
    """For surfaces that only carry artist ids (credits/performers), fetch the gating columns
    in one query, then enqueue the due ones."""
    ids = list(dict.fromkeys(artist_ids))
    if not ids:
        return
    rows = (await db.execute(
        select(Artist.id, Artist.artist_photo_checked_at, Artist.picture).where(Artist.id.in_(ids))
    )).all()
    for aid, checked_at, picture in rows:
        _safe(enqueue_artist_photo, aid, checked_at, has_photo=bool(picture))
