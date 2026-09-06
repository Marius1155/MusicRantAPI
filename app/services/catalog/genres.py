"""Genre pages: the genre itself plus the most popular work filed under it."""
from __future__ import annotations

from sqlalchemy import select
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


async def _genre_rows(db: AsyncSession, model, link, link_col, genre_id: int, *, limit: int, offset: int):
    """One page of a genre, ranked by the link row's mirrored popularity.

    The (genre_id, popularity_score DESC, entity_id DESC) index means this walks straight to the
    rows it returns: no sort, no count, and the same cost on page 1 as on page 50. Ordering by the
    entity's own column instead cost 20s for a genre like pop, because every row in the genre had
    to be read off disk to be sorted.

    Returns (rows, has_more).
    """
    want = limit + 1  # one extra row is how we know whether there's another page
    ids = (await db.execute(
        select(link_col)
        .where(link.genre_id == genre_id)
        .order_by(link.popularity_score.desc(), link_col.desc())
        .limit(want).offset(offset)
    )).scalars().all()

    has_more = len(ids) > limit
    ids = list(ids[:limit])
    if not ids:
        return [], has_more

    by_id = {r.id: r for r in (await db.execute(select(model).where(model.id.in_(ids)))).scalars().all()}
    return [by_id[i] for i in ids if i in by_id], has_more


def _page(items, *, limit: int, offset: int, has_more: bool):
    """Genre lists skip the exact COUNT: on a genre like pop it costs seconds to count rows nobody
    sees. The total is exact until it isn't (offset+len, plus 1 when there's more), which is all
    the client needs to page and to decide whether to show a "see all" arrow."""
    return {"items": items, "total": offset + len(items) + (1 if has_more else 0),
            "limit": limit, "offset": offset}


async def list_genre_projects(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[ProjectSummary]:
    rows, has_more = await _genre_rows(
        db, Project, ProjectGenresOrdered, ProjectGenresOrdered.project_id, genre_id,
        limit=limit, offset=offset,
    )
    items = await project_summaries(db, list(rows))
    return Paginated(**_page(items, limit=limit, offset=offset, has_more=has_more))


async def list_genre_songs(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[SongSummary]:
    rows, has_more = await _genre_rows(
        db, Song, SongGenresOrdered, SongGenresOrdered.song_id, genre_id,
        limit=limit, offset=offset,
    )
    items = await song_summaries(db, list(rows))
    return Paginated(**_page(items, limit=limit, offset=offset, has_more=has_more))


async def list_genre_artists(
    db: AsyncSession, genre_id: int, *, limit: int, offset: int
) -> Paginated[ArtistSummary]:
    rows, has_more = await _genre_rows(
        db, Artist, ArtistGenresOrdered, ArtistGenresOrdered.artist_id, genre_id,
        limit=limit, offset=offset,
    )
    items = artist_summaries(list(rows))
    return Paginated(**_page(items, limit=limit, offset=offset, has_more=has_more))
