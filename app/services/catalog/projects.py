"""Project detail + its related music-video / performance lists."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.genre import MusicGenre, ProjectGenresOrdered
from app.models.media import (
    Cover,
    CoverStatus,
    MusicVideo,
    PerformanceVideo,
    music_video_songs,
    performance_video_songs,
)
from app.models.music import Project, ProjectArtist, ProjectSong, Song
from app.schemas.common import (
    ArtistCredit,
    CategoryRatingOut,
    CoverRef,
    GenreRef,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
)
from app.schemas.detail import ProjectCore, ProjectDetailResponse, ProjectSongItem
from app.services import enrichment
from app.services.ratings import object_category_ratings
from app.services.catalog.builders import (
    music_video_summaries,
    performance_summaries,
    song_summaries,
)

# disc/track collapsed into one sortable key (positions are small, well under 100000)
_TRACK_ORDER = ProjectSong.disc_number * 100000 + ProjectSong.position


async def get_project_detail(db: AsyncSession, project_id: int) -> ProjectDetailResponse | None:
    project = await db.get(Project, project_id)
    if project is None:
        return None

    genre_rows = (await db.execute(
        select(MusicGenre.id, MusicGenre.title)
        .join(ProjectGenresOrdered, ProjectGenresOrdered.genre_id == MusicGenre.id)
        .where(ProjectGenresOrdered.project_id == project_id)
        .order_by(ProjectGenresOrdered.position)
    )).all()
    genres = [GenreRef(id=gid, title=t) for gid, t in genre_rows]

    artist_rows = (await db.execute(
        select(Artist.id, Artist.name, ProjectArtist.position)
        .join(ProjectArtist, ProjectArtist.artist_id == Artist.id)
        .where(ProjectArtist.project_id == project_id)
        .order_by(ProjectArtist.position)
    )).all()
    artists = [ArtistCredit(id=i, name=n, position=p) for i, n, p in artist_rows]
    # lazy enrichment: the album's cover/Apple data + its credited artists' photos
    enrichment.trigger_project(project)
    await enrichment.trigger_artists_by_id(db, [i for i, _, _ in artist_rows])

    placements = (await db.execute(
        select(ProjectSong.song_id, ProjectSong.position, ProjectSong.disc_number)
        .where(ProjectSong.project_id == project_id)
        .order_by(ProjectSong.disc_number, ProjectSong.position)
    )).all()
    song_ids = [r[0] for r in placements]
    models = (await db.execute(select(Song).where(Song.id.in_(song_ids)))).scalars().all()
    by_id = {s.id: s for s in models}
    ordered = [by_id[sid] for sid, _, _ in placements if sid in by_id]
    summary_by_id = {s.id: s for s in await song_summaries(db, ordered)}
    songs = [
        ProjectSongItem(**summary_by_id[sid].model_dump(), position=pos, disc_number=disc)
        for sid, pos, disc in placements if sid in summary_by_id
    ]

    cover_models = (await db.execute(
        select(Cover)
        .where(
            Cover.content_type == "projects",
            Cover.object_id == project_id,
            Cover.status == CoverStatus.APPROVED,
        )
        .order_by(Cover.position)
    )).scalars().all()
    covers = [CoverRef.model_validate(c) for c in cover_models]
    categories = [CategoryRatingOut(**c) for c in await object_category_ratings(db, "projects", project_id)]

    core = ProjectCore.model_validate(project)
    return ProjectDetailResponse(
        **core.model_dump(), genres=genres, artists=artists, songs=songs, covers=covers,
        categories=categories,
    )


async def list_project_music_videos(
    db: AsyncSession, project_id: int, *, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    """Music videos featuring any of the project's songs, each once, in track order."""
    base = (
        select(MusicVideo)
        .join(music_video_songs, music_video_songs.c.music_video_id == MusicVideo.id)
        .join(ProjectSong, ProjectSong.song_id == music_video_songs.c.song_id)
        .where(ProjectSong.project_id == project_id)
        .group_by(MusicVideo.id)
    )
    total = await db.scalar(
        select(func.count()).select_from(base.order_by(None).subquery())
    )
    rows = (await db.execute(
        base.order_by(func.min(_TRACK_ORDER)).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=music_video_summaries(rows), total=total or 0, limit=limit, offset=offset)


async def list_project_performances(
    db: AsyncSession, project_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Performances featuring any of the project's songs, each once, in track order."""
    base = (
        select(PerformanceVideo)
        .join(performance_video_songs, performance_video_songs.c.performance_video_id == PerformanceVideo.id)
        .join(ProjectSong, ProjectSong.song_id == performance_video_songs.c.song_id)
        .where(ProjectSong.project_id == project_id)
        .group_by(PerformanceVideo.id)
    )
    total = await db.scalar(
        select(func.count()).select_from(base.order_by(None).subquery())
    )
    rows = (await db.execute(
        base.order_by(func.min(_TRACK_ORDER)).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(items=performance_summaries(rows), total=total or 0, limit=limit, offset=offset)
