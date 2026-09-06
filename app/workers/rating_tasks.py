"""Async roll-up of artist + event-series rating averages (heavier than the in-tx
object/user updates, so they run off the request). Latest-only, via review_artists."""
from __future__ import annotations

import logging

from sqlalchemy import distinct, func, select

from app.core.database import async_session_factory
from app.core.tasks import run_bg
from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.social import Review, ReviewArtist
from app.services.popularity import object_popularity, sync_link_rows
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

# content_type -> the per-type average column on Artist
_ARTIST_TYPE_FIELD = {
    "projects": "projects_star_average",
    "songs": "songs_star_average",
    "music_videos": "music_videos_star_average",
    "performance_videos": "performances_star_average",
    "covers": "covers_star_average",
}


def enqueue_artist_rating_recompute(artist_ids) -> None:
    ids = [int(a) for a in artist_ids]
    if ids:
        run_bg(recompute_artist_ratings.delay, ids)


def enqueue_series_rating_recompute(series_ids) -> None:
    ids = [int(s) for s in series_ids]
    if ids:
        run_bg(recompute_series_ratings.delay, ids)


@celery_app.task(name="app.workers.rating_tasks.recompute_artist_ratings")
def recompute_artist_ratings(artist_ids) -> None:
    run_async(_recompute_artist_ratings(artist_ids))


async def _recompute_artist_ratings(artist_ids) -> None:
    async with async_session_factory() as session:
        for artist_id in artist_ids:
            artist = await session.get(Artist, artist_id)
            if artist is None:
                continue
            base = (
                select(Review)
                .join(ReviewArtist, ReviewArtist.review_id == Review.id)
                .where(
                    ReviewArtist.artist_id == artist_id,
                    Review.is_latest.is_(True),
                    Review.is_deleted.is_(False),
                    Review.stars.is_not(None),
                    Review.content_type.is_not(None),
                )
                .subquery()
            )
            # per-type averages
            for field in _ARTIST_TYPE_FIELD.values():
                setattr(artist, field, 0.0)
            per_type = await session.execute(
                select(base.c.content_type, func.avg(base.c.stars)).group_by(base.c.content_type)
            )
            for content_type, avg in per_type.all():
                field = _ARTIST_TYPE_FIELD.get(content_type)
                if field:
                    setattr(artist, field, round(float(avg), 4))
            # overall average + distinct reviewers + popularity (review count + recency)
            overall = await session.execute(
                select(
                    func.avg(base.c.stars),
                    func.count(distinct(base.c.user_id)),
                    func.count(),
                    func.max(base.c.date_created),
                )
            )
            avg, reviewers, reviews, last_reviewed = overall.one()
            artist.star_average = round(float(avg), 4) if avg is not None else 0.0
            artist.distinct_reviewers = int(reviewers or 0)
            artist.popularity_score = object_popularity(int(reviews or 0), last_reviewed)
            # The artist's genre rows rank by this, so they move with it.
            await session.flush()
            await sync_link_rows(session, "artists", artist.id)
        await session.commit()


@celery_app.task(name="app.workers.rating_tasks.recompute_series_ratings")
def recompute_series_ratings(series_ids) -> None:
    run_async(_recompute_series_ratings(series_ids))


async def _recompute_series_ratings(series_ids) -> None:
    async with async_session_factory() as session:
        for series_id in series_ids:
            series = await session.get(EventSeries, series_id)
            if series is None:
                continue
            row = (await session.execute(
                select(func.avg(Review.stars), func.count(), func.max(Review.date_created))
                .join(Event, Event.id == Review.object_id)
                .where(
                    Review.content_type == "events",
                    Event.series_id == series_id,
                    Review.is_latest.is_(True),
                    Review.is_deleted.is_(False),
                    Review.stars.is_not(None),
                )
            )).one()
            avg, reviews, last_reviewed = row
            series.star_average = round(float(avg), 4) if avg is not None else 0.0
            series.popularity_score = object_popularity(int(reviews or 0), last_reviewed)
        await session.commit()
