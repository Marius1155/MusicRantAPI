"""Lazy Apple Music enrichment: look a song/album up by ISRC/UPC and cache the result."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.sqs import send_enrichment
from app.core.throttle import acquire
from app.integrations.apple_music import (
    AppleRateLimited,
    lookup_album_by_upc,
    lookup_song_by_isrcs,
)
from app.models.music import Project, Song
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

_BUCKET_KEY = "ratelimit:apple"


class _Throttled(Exception):
    """No rate-limit token available right now; retry shortly."""


def _rate_params() -> tuple[float, float]:
    rate = settings.APPLE_MUSIC_RATE_PER_SEC
    return rate, max(rate, 1.0)  # capacity allows a ~1s burst


def apple_enrichment_due(checked_at: datetime | None) -> bool:
    """True if we've never checked or the last check is older than the gate window."""
    if checked_at is None:
        return True
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.APPLE_ENRICH_TTL_DAYS)
    return checked_at < cutoff


def enqueue_song_enrichment(
    song_id: int, checked_at: datetime | None = None, force: bool = False
) -> None:
    if force or apple_enrichment_due(checked_at):
        if settings.ENRICHMENT_VIA_LAMBDA:
            send_enrichment("enrich_song", song_id)
        else:
            enrich_song.delay(song_id)


def enqueue_album_enrichment(
    project_id: int, checked_at: datetime | None = None, force: bool = False
) -> None:
    if force or apple_enrichment_due(checked_at):
        if settings.ENRICHMENT_VIA_LAMBDA:
            send_enrichment("enrich_album", project_id)
        else:
            enrich_album.delay(project_id)


# Tasks

@celery_app.task(
    bind=True, name="app.workers.apple_tasks.enrich_song", max_retries=20
)
def enrich_song(self, song_id: int) -> None:
    try:
        run_async(_enrich_song_async(song_id))
    except _Throttled:
        raise self.retry(countdown=2)
    except AppleRateLimited:
        raise self.retry(countdown=30)


async def _enrich_song_async(song_id: int) -> None:
    async with async_session_factory() as session:
        song = await session.get(Song, song_id)
        if song is None:
            return
        isrcs = song.isrcs or ([song.isrc] if song.isrc else [])

    now = datetime.now(timezone.utc)
    result = None
    if isrcs:
        rate, capacity = _rate_params()
        if not await acquire(_BUCKET_KEY, rate, capacity):
            raise _Throttled()
        result = await lookup_song_by_isrcs(isrcs)

    async with async_session_factory() as session:
        async with session.begin():
            song = await session.get(Song, song_id)
            if song is None:
                return
            song.apple_checked_at = now  # negative-cache: set even on a miss
            if result:
                if result.get("url"):
                    song.apple_music = result["url"]
                if result.get("preview"):
                    song.preview = result["preview"]
                if result.get("id"):
                    song.apple_music_id = result["id"]


@celery_app.task(
    bind=True, name="app.workers.apple_tasks.enrich_album", max_retries=20
)
def enrich_album(self, project_id: int) -> None:
    try:
        run_async(_enrich_album_async(project_id))
    except _Throttled:
        raise self.retry(countdown=2)
    except AppleRateLimited:
        raise self.retry(countdown=30)


async def _enrich_album_async(project_id: int) -> None:
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        barcode = project.barcode

    now = datetime.now(timezone.utc)
    result = None
    if barcode:
        rate, capacity = _rate_params()
        if not await acquire(_BUCKET_KEY, rate, capacity):
            raise _Throttled()
        result = await lookup_album_by_upc(barcode)

    async with async_session_factory() as session:
        async with session.begin():
            project = await session.get(Project, project_id)
            if project is None:
                return
            project.apple_checked_at = now  # negative-cache (also covers no-barcode albums)
            if result:
                if result.get("url"):
                    project.apple_music = result["url"]
                if result.get("id"):
                    project.apple_music_id = result["id"]
