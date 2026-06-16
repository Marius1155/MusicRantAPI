"""Event & event-series detail + their related lists (songs performed, performers,
performances, sibling events, popular events/series)."""
from __future__ import annotations

from sqlalchemy import func, select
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
    EventSummary,
    EventSeriesRef,
    EventSeriesSummary,
    Paginated,
    PerformanceSummary,
    SongSummary,
)
from app.schemas.detail import EventCore, EventDetailResponse, EventSeriesDetailResponse
from app.services.catalog.builders import (
    artist_summaries,
    event_summaries,
    event_series_summaries,
    performance_summaries,
    song_summaries,
)

_POP_EVENT = (Event.popularity_score.desc(), Event.star_average.desc(), Event.id.desc())
_POP_PERF = (
    PerformanceVideo.popularity_score.desc(),
    PerformanceVideo.star_average.desc(),
    PerformanceVideo.id.desc(),
)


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
    return EventDetailResponse(**core.model_dump(), series=series)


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
    total = await db.scalar(select(func.count()).select_from(base.order_by(None).subquery()))
    rows = (await db.execute(
        base.order_by(Song.popularity_score.desc(), Song.star_average.desc(), Song.id.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=await song_summaries(db, rows), total=total or 0, limit=limit, offset=offset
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
    total = await db.scalar(select(func.count()).select_from(base.order_by(None).subquery()))
    rows = (await db.execute(
        base.order_by(Artist.popularity_score.desc(), Artist.star_average.desc(), Artist.id.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=artist_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_event_performances(
    db: AsyncSession, event_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    base = select(PerformanceVideo).where(PerformanceVideo.event_id == event_id)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(*_POP_PERF).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=performance_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_series_events(
    db: AsyncSession, series_id: int, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSummary]:
    """Most popular events of a series."""
    base = select(Event).where(Event.series_id == series_id)
    if exclude is not None:
        base = base.where(Event.id != exclude)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(*_POP_EVENT).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=event_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_series_performances(
    db: AsyncSession, series_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Most popular performances that took place at any event of the series."""
    base = (
        select(PerformanceVideo)
        .join(Event, Event.id == PerformanceVideo.event_id)
        .where(Event.series_id == series_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(*_POP_PERF).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=performance_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_popular_events(
    db: AsyncSession, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSummary]:
    base = select(Event)
    if exclude is not None:
        base = base.where(Event.id != exclude)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(*_POP_EVENT).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=event_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_popular_event_series(
    db: AsyncSession, *, exclude: int | None, limit: int, offset: int
) -> Paginated[EventSeriesSummary]:
    base = select(EventSeries)
    if exclude is not None:
        base = base.where(EventSeries.id != exclude)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(
            EventSeries.popularity_score.desc(), EventSeries.star_average.desc(), EventSeries.id.desc()
        )
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=event_series_summaries(rows), total=total or 0, limit=limit, offset=offset)
