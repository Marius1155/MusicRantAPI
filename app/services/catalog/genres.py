"""Genre pages: the genre itself plus the most popular work filed under it."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.genre import ArtistGenresOrdered, MusicGenre, ProjectGenresOrdered, SongGenresOrdered
from app.models.music import Project, Song
from app.schemas.common import ArtistSummary, Paginated, ProjectSummary, SongSummary
from app.schemas.detail import GenreDetailResponse
from app.services.catalog.builders import artist_summaries, project_summaries, song_summaries


async def get_genre_detail(db: AsyncSession, genre_id: int) -> GenreDetailResponse | None:
    genre = await db.get(MusicGenre, genre_id)
    return None if genre is None else GenreDetailResponse.model_validate(genre)


async def list_genre_projects(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[ProjectSummary]:
    base = (
        select(Project)
        .join(ProjectGenresOrdered, ProjectGenresOrdered.project_id == Project.id)
        .where(ProjectGenresOrdered.genre_id == genre_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(Project.popularity_score.desc(), Project.star_average.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=await project_summaries(db, list(rows)), total=total or 0, limit=limit, offset=offset
    )


async def list_genre_songs(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[SongSummary]:
    base = (
        select(Song)
        .join(SongGenresOrdered, SongGenresOrdered.song_id == Song.id)
        .where(SongGenresOrdered.genre_id == genre_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(Song.popularity_score.desc(), Song.star_average.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=await song_summaries(db, list(rows)), total=total or 0, limit=limit, offset=offset
    )


async def list_genre_artists(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[ArtistSummary]:
    base = (
        select(Artist)
        .join(ArtistGenresOrdered, ArtistGenresOrdered.artist_id == Artist.id)
        .where(ArtistGenresOrdered.genre_id == genre_id)
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(Artist.popularity_score.desc(), Artist.star_average.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return Paginated(
        items=artist_summaries(list(rows)), total=total or 0, limit=limit, offset=offset
    )
