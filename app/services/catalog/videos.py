"""Music-video & performance detail + their related project / video lists."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event
from app.models.media import (
    MusicVideo,
    PerformanceVideo,
    music_video_songs,
    performance_video_artists,
    performance_video_songs,
)
from app.models.music import Project, ProjectSong, Song, SongArtist
from app.schemas.common import (
    ArtistRef,
    CategoryRatingOut,
    EventRef,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    ProjectSummary,
)
from app.schemas.detail import (
    MusicVideoCore,
    MusicVideoDetailResponse,
    PerformanceCore,
    PerformanceDetailResponse,
)
from app.services import enrichment
from app.services.ratings import object_category_ratings
from app.services.catalog.paging import paged
from app.services.catalog.builders import (
    music_video_summaries,
    performance_summaries,
    project_summaries,
    song_summaries,
)

_POPULAR = lambda m: (m.popularity_score.desc(), m.id.desc())  # noqa: E731


async def _songs_of(db: AsyncSession, junction, junction_id_col, owner_id: int) -> list[Song]:
    return (await db.execute(
        select(Song).join(junction, junction.c.song_id == Song.id)
        .where(junction_id_col == owner_id).order_by(Song.id)
    )).scalars().all()


async def _categories(db: AsyncSession, content_type: str, object_id: int) -> list[CategoryRatingOut]:
    return [CategoryRatingOut(**c) for c in await object_category_ratings(db, content_type, object_id)]


async def get_music_video_detail(db: AsyncSession, mv_id: int) -> MusicVideoDetailResponse | None:
    mv = await db.get(MusicVideo, mv_id)
    if mv is None:
        return None
    songs = await _songs_of(db, music_video_songs, music_video_songs.c.music_video_id, mv_id)
    core = MusicVideoCore.model_validate(mv)
    return MusicVideoDetailResponse(
        **core.model_dump(), songs=await song_summaries(db, songs),
        categories=await _categories(db, "music_videos", mv_id),
    )


async def get_performance_detail(db: AsyncSession, pv_id: int) -> PerformanceDetailResponse | None:
    pv = await db.get(PerformanceVideo, pv_id)
    if pv is None:
        return None
    songs = await _songs_of(db, performance_video_songs, performance_video_songs.c.performance_video_id, pv_id)
    performer_rows = (await db.execute(
        select(Artist.id, Artist.name)
        .join(performance_video_artists, performance_video_artists.c.artist_id == Artist.id)
        .where(performance_video_artists.c.performance_video_id == pv_id)
        .order_by(Artist.id)
    )).all()
    performers = [ArtistRef(id=i, name=n) for i, n in performer_rows]
    await enrichment.trigger_artists_by_id(db, [i for i, _ in performer_rows])  # performers' photos
    event = None
    if pv.event_id is not None:
        ev = await db.get(Event, pv.event_id)
        if ev is not None:
            event = EventRef(id=ev.id, name=ev.name, date=ev.date)
    core = PerformanceCore.model_validate(pv)
    return PerformanceDetailResponse(
        **core.model_dump(), performers=performers, event=event,
        songs=await song_summaries(db, songs),
        categories=await _categories(db, "performance_videos", pv_id),
    )


async def _projects_for_songs(
    db: AsyncSession, junction, junction_id_col, owner_id: int, *, limit: int, offset: int
) -> Paginated[ProjectSummary]:
    """Projects whose tracklist includes a song from this video, each once, in song order.

    Grouped on ids in a subquery: Project eager-loads its label with a join, and grouping the
    entity itself would drag those columns into the GROUP BY (Postgres refuses)."""
    hits = (
        select(ProjectSong.project_id.label("pid"), func.min(junction.c.song_id).label("first_song"))
        .join(junction, junction.c.song_id == ProjectSong.song_id)
        .where(junction_id_col == owner_id)
        .group_by(ProjectSong.project_id)
        .subquery()
    )
    base = select(Project).join(hits, hits.c.pid == Project.id)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(hits.c.first_song, Project.id),
        build=lambda page: project_summaries(db, page),
    )


async def list_mv_projects(db, mv_id, *, limit, offset):
    return await _projects_for_songs(
        db, music_video_songs, music_video_songs.c.music_video_id, mv_id, limit=limit, offset=offset
    )


async def list_perf_projects(db, pv_id, *, limit, offset):
    return await _projects_for_songs(
        db, performance_video_songs, performance_video_songs.c.performance_video_id, pv_id,
        limit=limit, offset=offset,
    )


async def list_mv_related_music_videos(
    db: AsyncSession, mv_id: int, *, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    """Other music videos credited to the artists of this video's songs, by popularity."""
    artist_ids = (
        select(SongArtist.artist_id)
        .join(music_video_songs, music_video_songs.c.song_id == SongArtist.song_id)
        .where(music_video_songs.c.music_video_id == mv_id)
        .scalar_subquery()
    )
    base = (
        select(MusicVideo)
        .join(music_video_songs, music_video_songs.c.music_video_id == MusicVideo.id)
        .join(SongArtist, SongArtist.song_id == music_video_songs.c.song_id)
        .where(SongArtist.artist_id.in_(artist_ids), MusicVideo.id != mv_id)
        .group_by(MusicVideo.id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_POPULAR(MusicVideo),
        build=lambda page: music_video_summaries(page),
    )


async def list_perf_related_performances(
    db: AsyncSession, pv_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Other performances by this performance's performers, by popularity."""
    performer_ids = (
        select(performance_video_artists.c.artist_id)
        .where(performance_video_artists.c.performance_video_id == pv_id)
        .scalar_subquery()
    )
    base = (
        select(PerformanceVideo)
        .join(
            performance_video_artists,
            performance_video_artists.c.performance_video_id == PerformanceVideo.id,
        )
        .where(
            performance_video_artists.c.artist_id.in_(performer_ids),
            PerformanceVideo.id != pv_id,
        )
        .group_by(PerformanceVideo.id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_POPULAR(PerformanceVideo),
        build=lambda page: performance_summaries(page),
    )


async def list_mv_performances(
    db: AsyncSession, mv_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Live performances of any song in this music video, by popularity."""
    songs = select(music_video_songs.c.song_id).where(music_video_songs.c.music_video_id == mv_id)
    hits = (
        select(performance_video_songs.c.performance_video_id.label("pid"))
        .where(performance_video_songs.c.song_id.in_(songs))
        .distinct()
        .subquery()
    )
    base = select(PerformanceVideo).join(hits, hits.c.pid == PerformanceVideo.id)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_POPULAR(PerformanceVideo),
        build=lambda page: performance_summaries(page),
    )


async def list_perf_music_videos(
    db: AsyncSession, pv_id: int, *, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    """Music videos of any song in this performance, by popularity."""
    songs = select(performance_video_songs.c.song_id).where(performance_video_songs.c.performance_video_id == pv_id)
    hits = (
        select(music_video_songs.c.music_video_id.label("mid"))
        .where(music_video_songs.c.song_id.in_(songs))
        .distinct()
        .subquery()
    )
    base = select(MusicVideo).join(hits, hits.c.mid == MusicVideo.id)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_POPULAR(MusicVideo),
        build=lambda page: music_video_summaries(page),
    )
