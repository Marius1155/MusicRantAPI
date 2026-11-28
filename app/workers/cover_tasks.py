"""Lazy album-cover upload, enqueued when an album is first viewed or searched."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.sqs import send_enrichment
from app.imports.musicbrainz.covers import CoverUploadError, upload_release_group_cover
from app.imports.musicbrainz.importers import upsert_cover
from sqlalchemy import select

from app.models.media import Cover
from app.models.music import Project
from app.services.cache_invalidation import purge_object
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


def cover_upload_due(checked_at: datetime | None) -> bool:
    if checked_at is None:
        return True
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.COVER_ENRICH_TTL_DAYS)
    return checked_at < cutoff


def enqueue_cover_upload(
    project_id: int, checked_at: datetime | None = None, force: bool = False
) -> None:
    if force or cover_upload_due(checked_at):
        if settings.ENRICHMENT_VIA_LAMBDA:
            send_enrichment("upload_album_cover", project_id)
        else:
            upload_album_cover.delay(project_id)


@celery_app.task(
    bind=True, name="app.workers.cover_tasks.upload_album_cover", max_retries=5
)
def upload_album_cover(self, project_id: int) -> None:
    try:
        run_async(_upload_album_cover_async(project_id))
    except CoverUploadError as exc:
        raise self.retry(countdown=30, exc=exc)


async def _upload_album_cover_async(project_id: int) -> None:
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        rg_mbid = project.release_group_mbid

    now = datetime.now(timezone.utc)
    # Pass the existing URL so a refresh writes a new version rather than overwriting one
    # CloudFront is already caching.
    async with async_session_factory() as session:
        current_url = await session.scalar(
            select(Cover.image).where(
                Cover.content_type == "projects", Cover.object_id == project_id, Cover.position == 1
            )
        )
    result = await upload_release_group_cover(rg_mbid, current_url) if rg_mbid else None

    async with async_session_factory() as session:
        async with session.begin():
            project = await session.get(Project, project_id)
            if project is None:
                return
            project.cover_checked_at = now  # set even on a miss, so we don't re-check every view
            if result:
                url, colors = result
                await upsert_cover(session, project_id, url, colors)

    # The album's cached detail still says it has no artwork; without this the cover the user
    # is waiting for stays invisible for the rest of the edge TTL.
    await purge_object("projects", project_id)
