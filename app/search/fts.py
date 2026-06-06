"""Postgres full-text + trigram search over the searchable models."""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.models.social import Review
from app.models.user import User

DEFAULT_LIMIT = 20


def _unaccent(value):
    return func.immutable_unaccent(value)


async def search(
    session: AsyncSession, model, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> list:
    """Search one model by full-text rank plus trigram similarity, accent-insensitive."""
    q = (query or "").strip()
    if not q:
        return []
    tsquery = func.websearch_to_tsquery("simple", _unaccent(q))
    rank = func.ts_rank(model.search_vector, tsquery)
    sim = func.similarity(_unaccent(model.search_text), _unaccent(q))
    stmt = (
        select(model)
        .where(
            or_(
                model.search_vector.op("@@")(tsquery),
                _unaccent(model.search_text).op("%")(_unaccent(q)),
            )
        )
        .order_by((rank + sim).desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await session.execute(stmt)).scalars())


async def search_albums(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, Project, q, **kw)


async def search_songs(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, Song, q, **kw)


async def search_artists(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, Artist, q, **kw)


async def search_music_videos(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, MusicVideo, q, **kw)


async def search_performances(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, PerformanceVideo, q, **kw)


async def search_events(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, Event, q, **kw)


async def search_event_series(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, EventSeries, q, **kw)


async def search_posts(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, Review, q, **kw)


async def search_users(session: AsyncSession, q: str, **kw) -> list:
    return await search(session, User, q, **kw)
