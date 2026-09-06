"""Song detail: the track's own rating, who made it, and where it turns up."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.genre import MusicGenre, SongGenresOrdered
from app.models.media import MusicVideo, PerformanceVideo, music_video_songs, performance_video_songs
from app.models.music import Project, ProjectSong, Song, SongArtist
from app.schemas.common import (
    ArtistCredit,
    CategoryRatingOut,
    GenreRef,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
)
from app.schemas.detail import SongDetailResponse
from app.services import enrichment
from app.services.catalog.builders import (
    music_video_summaries,
    performance_summaries,
    project_summaries,
    _project_primary_covers,
)
from app.services.ratings import object_category_ratings


async def get_song_detail(db: AsyncSession, song_id: int) -> SongDetailResponse | None:
    song = await db.get(Song, song_id)
    if song is None:
        return None
    enrichment.trigger_songs([song])  # lazy Apple lookup for the preview clip

    resp = SongDetailResponse.model_validate(song)

    artist_rows = (await db.execute(
        select(Artist.id, Artist.name, SongArtist.position)
        .join(SongArtist, SongArtist.artist_id == Artist.id)
        .where(SongArtist.song_id == song_id)
        .order_by(SongArtist.position)
    )).all()
    resp.artists = [ArtistCredit(id=i, name=n, position=p) for i, n, p in artist_rows]

    genre_rows = (await db.execute(
        select(MusicGenre.id, MusicGenre.title)
        .join(SongGenresOrdered, SongGenresOrdered.genre_id == MusicGenre.id)
        .where(SongGenresOrdered.song_id == song_id)
        .order_by(SongGenresOrdered.position)
    )).all()
    resp.genres = [GenreRef(id=gid, title=t) for gid, t in genre_rows]

    # Every release the track is on, most popular first — the first one lends it its artwork.
    projects = (await db.execute(
        select(Project)
        .join(ProjectSong, ProjectSong.project_id == Project.id)
        .where(ProjectSong.song_id == song_id)
        .order_by(Project.popularity_score.desc(), Project.release_date.desc())
        .limit(20)
    )).scalars().all()
    resp.projects = await project_summaries(db, list(projects))
    if projects:
        covers = await _project_primary_covers(db, [projects[0].id])
        resp.cover = covers.get(projects[0].id)

    resp.categories = [
        CategoryRatingOut(**c) for c in await object_category_ratings(db, "songs", song_id)
    ]
    return resp


async def list_song_music_videos(
    db: AsyncSession, song_id: int, *, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    base = (
        select(MusicVideo)
        .join(music_video_songs, music_video_songs.c.music_video_id == MusicVideo.id)
        .where(music_video_songs.c.song_id == song_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(MusicVideo.popularity_score.desc()).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=music_video_summaries(list(rows)), total=total or 0, limit=limit, offset=offset
    )


async def list_song_performances(
    db: AsyncSession, song_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    base = (
        select(PerformanceVideo)
        .join(performance_video_songs, performance_video_songs.c.performance_video_id == PerformanceVideo.id)
        .where(performance_video_songs.c.song_id == song_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(PerformanceVideo.popularity_score.desc()).limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=performance_summaries(list(rows)), total=total or 0, limit=limit, offset=offset
    )
