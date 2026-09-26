"""Event & event-series detail + their related lists (songs performed, performers,
performances, sibling events, popular events/series)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import (
    PerformanceVideo,
    performance_video_artists,
    performance_video_songs,
)
from app.models.music import Song
from app.schemas.common import (
    ArtistSummary,
    CategoryRatingOut,
    EventSummary,
    EventSeriesRef,
    EventSeriesSummary,
    Paginated,
    PerformanceSummary,
    SongSummary,
)
from app.schemas.detail import EventCore, EventDetailResponse, EventSeriesDetailResponse
from app.services.ratings import object_category_ratings
from app.services.catalog.paging import paged
from app.services.catalog.builders import (
    artist_summaries,
    event_summaries,
    event_series_summaries,
    performance_summaries,
    song_summaries,
)

_POP_EVENT = (Event.popularity_score.desc(), Event.id.desc())
_POP_PERF = (PerformanceVideo.popularity_score.desc(), PerformanceVideo.id.desc())


async def get_event_detail(db: AsyncSession, event_id: int) -> EventDetailResponse | None:
    event = await db.get(Event, event_id)
    if event is None:
        return None
    series = None
    if event.series_id is not None:
        s = await db.get(EventSeries, event.series_id)
        if s is not None:
            series = EventSeriesRef.model_validate(s)
    core = EventCore.model_validate(event)
    categories = [CategoryRatingOut(**c) for c in await object_category_ratings(db, "events", event_id)]
    return EventDetailResponse(**core.model_dump(), series=series, categories=categories)


async def get_event_series_detail(db: AsyncSession, series_id: int) -> EventSeriesDetailResponse | None:
    s = await db.get(EventSeries, series_id)
    if s is None:
        return None
    return EventSeriesDetailResponse.model_validate(s)


async def list_event_songs(
    db: AsyncSession, event_id: int, *, limit: int, offset: int
) -> Paginated[SongSummary]:
    """Distinct songs performed at the event, by song popularity."""
    base = (
        select(Song)
        .join(performance_video_songs, performance_video_songs.c.song_id == Song.id)
        .join(PerformanceVideo, PerformanceVideo.id == performance_video_songs.c.performance_video_id)
        .where(PerformanceVideo.event_id == event_id)
        .group_by(Song.id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(Song.popularity_score.desc(), Song.id.desc()),
        build=lambda page: song_summaries(db, page),
    )


async def list_event_artists(
    db: AsyncSession, event_id: int, *, limit: int, offset: int
) -> Paginated[ArtistSummary]:
    """Distinct artists who performed at the event, by popularity."""
    base = (
        select(Artist)
        .join(performance_video_artists, performance_video_artists.c.artist_id == Artist.id)
        .join(PerformanceVideo, PerformanceVideo.id == performance_video_artists.c.performance_video_id)
        .where(PerformanceVideo.event_id == event_id)
        .group_by(Artist.id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(Artist.popularity_score.desc(), Artist.id.desc()),
        build=artist_summaries,
    )


async def list_event_performances(
    db: AsyncSession, event_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    base = select(PerformanceVideo).where(PerformanceVideo.event_id == event_id)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(_POP_PERF),
        build=lambda page: performance_summaries(page),
    )


async def list_series_events(
    db: AsyncSession, series_id: int, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSummary]:
    """Most popular events of a series."""
    base = select(Event).where(Event.series_id == series_id)
    if exclude is not None:
        base = base.where(Event.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(_POP_EVENT),
        build=lambda page: event_summaries(page),
    )


async def list_series_performances(
    db: AsyncSession, series_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Most popular performances that took place at any event of the series."""
    base = (
        select(PerformanceVideo)
        .join(Event, Event.id == PerformanceVideo.event_id)
        .where(Event.series_id == series_id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(_POP_PERF),
        build=lambda page: performance_summaries(page),
    )


async def list_popular_events(
    db: AsyncSession, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSummary]:
    base = select(Event)
    if exclude is not None:
        base = base.where(Event.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(_POP_EVENT),
        build=lambda page: event_summaries(page),
    )


async def list_popular_event_series(
    db: AsyncSession, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSeriesSummary]:
    base = select(EventSeries)
    if exclude is not None:
        base = base.where(EventSeries.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(EventSeries.popularity_score.desc(), EventSeries.id.desc()),
        build=event_series_summaries,
    )
