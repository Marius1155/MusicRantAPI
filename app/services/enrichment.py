"""Fire the lazy enrichment tasks when a catalog entity surfaces - in search, on a card, or
on a detail view. Each enqueue helper is gated by the entity's *_checked_at + a TTL, so
calling these on every surface is cheap: the Celery task is only queued when something is
actually due, and after it runs nothing re-fires for the TTL window.

These run on read paths, so enqueue failures are swallowed - a broker hiccup must never break
a search or a page load.
"""
from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models.artist import Artist
from app.services.artist_photo import artist_photo_due
from app.workers.apple_tasks import (
    apple_enrichment_due, enqueue_album_enrichment, enqueue_song_enrichment,
)
from app.workers.artist_photo_tasks import enqueue_artist_photo
from app.workers.cover_tasks import cover_upload_due, enqueue_cover_upload

logger = logging.getLogger(__name__)

# Hold references to in-flight fire-and-forget tasks; asyncio only weak-refs scheduled
# tasks, so without this they could be GC'd mid-publish.
_pending: set[asyncio.Task] = set()


def _run_inline(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception:  # never let an enrichment enqueue break a read
        logger.warning("enrichment enqueue failed", exc_info=True)


def _safe(fn, *args, **kwargs) -> None:
    """Enqueue without blocking the caller.

    The enqueue does blocking network I/O (publishing to the SQS broker). These triggers
    fire from read endpoints running on the async event loop, so doing it inline freezes
    the loop and can stall the whole request (and collide with the request's in-flight DB
    connection). When a loop is running we offload to a thread and fire-and-forget; with no
    running loop (sync/worker contexts) we just run it inline.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _run_inline(fn, *args, **kwargs)
        return

    async def _bg() -> None:
        try:
            await run_in_threadpool(fn, *args, **kwargs)
        except Exception:
            logger.warning("enrichment enqueue failed", exc_info=True)

    task = loop.create_task(_bg())
    _pending.add(task)
    task.add_done_callback(_pending.discard)


# (kind, id) -> when this process last queued it. The job stamps *_checked_at only when it
# finishes, so until then every page that shows the entity would queue it again.
_recent: dict[tuple[str, int], float] = {}
_RECENT_TTL_SEC = 600
_RECENT_MAX = 50_000


def _claim(kind: str, object_id: int) -> bool:
    now = time.monotonic()
    last = _recent.get((kind, object_id))
    if last is not None and now - last < _RECENT_TTL_SEC:
        return False
    if len(_recent) >= _RECENT_MAX:
        _recent.clear()
    _recent[(kind, object_id)] = now
    return True


# The due-checks run here, inline: they are a date comparison. Handing every card to the
# thread pool just to find nothing due was two thread hops per card on every list.

def trigger_artist(artist) -> None:
    _trigger_artist(artist.id, artist.artist_photo_checked_at, bool(artist.picture))


def _trigger_artist(artist_id: int, checked_at, has_photo: bool) -> None:
    if artist_photo_due(checked_at, has_photo) and _claim("artist", artist_id):
        _safe(enqueue_artist_photo, artist_id, checked_at, has_photo=has_photo)


def trigger_artists(artists) -> None:
    for a in artists:
        trigger_artist(a)


def trigger_project(project) -> None:
    if cover_upload_due(project.cover_checked_at) and _claim("cover", project.id):
        _safe(enqueue_cover_upload, project.id, project.cover_checked_at)       # Cover Art Archive
    if apple_enrichment_due(project.apple_checked_at) and _claim("album", project.id):
        _safe(enqueue_album_enrichment, project.id, project.apple_checked_at)   # Apple links/preview


def trigger_projects(projects) -> None:
    for p in projects:
        trigger_project(p)


def trigger_song(song) -> None:
    if apple_enrichment_due(song.apple_checked_at) and _claim("song", song.id):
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
        _trigger_artist(aid, checked_at, bool(picture))
