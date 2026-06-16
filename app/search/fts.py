"""Postgres full-text + trigram search over the searchable models.

Every model carries a `search_text` column with a GIN tsvector index (FTS) plus a GIN
trigram index on immutable_unaccent(search_text) (fuzzy). A query matches on either and is
ranked by ts_rank + trigram similarity, so the OR lets Postgres bitmap-OR both indexes.
"""
from __future__ import annotations

from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.models.social import Review
from app.models.user import User

DEFAULT_LIMIT = 20

# Catalog types blended into the unified music search, in no particular order
# (results are interleaved by relevance, not by type).
MUSIC_TARGETS = [
    ("songs", Song),
    ("projects", Project),
    ("artists", Artist),
    ("music_videos", MusicVideo),
    ("performance_videos", PerformanceVideo),
    ("events", Event),
    ("event_series", EventSeries),
]


def _unaccent(value):
    return func.immutable_unaccent(value)


def _match(model, tsquery, qq):
    return or_(
        model.search_vector.op("@@")(tsquery),
        _unaccent(model.search_text).op("%")(qq),
    )


def _score(model, tsquery, qq):
    return func.ts_rank(model.search_vector, tsquery) + func.similarity(
        _unaccent(model.search_text), qq
    )


async def search(
    session: AsyncSession,
    model,
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    extra_where=None,
) -> list:
    """Search one model by full-text rank plus trigram similarity, accent-insensitive."""
    q = (query or "").strip()
    if not q:
        return []
    qq = _unaccent(q)
    tsquery = func.websearch_to_tsquery("simple", qq)
    stmt = (
        select(model)
        .where(_match(model, tsquery, qq))
        .order_by(_score(model, tsquery, qq).desc())
        .limit(limit)
        .offset(offset)
    )
    for cond in extra_where or []:
        stmt = stmt.where(cond)
    return list((await session.execute(stmt)).scalars())


async def search_music(
    session: AsyncSession, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> list[tuple[str, int]]:
    """Blended catalog search: returns (content_type, id) ranked across all music types,
    most relevant first. One UNION ALL query; each branch hits its own GIN indexes."""
    q = (query or "").strip()
    if not q:
        return []
    qq = _unaccent(q)
    tsquery = func.websearch_to_tsquery("simple", qq)
    branches = [
        select(
            literal(label).label("type"),
            model.id.label("id"),
            _score(model, tsquery, qq).label("score"),
        ).where(_match(model, tsquery, qq))
        for label, model in MUSIC_TARGETS
    ]
    combined = union_all(*branches).subquery()
    stmt = (
        select(combined.c.type, combined.c.id)
        .order_by(combined.c.score.desc())
        .limit(limit)
        .offset(offset)
    )
    return [(t, i) for t, i in (await session.execute(stmt)).all()]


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
    # Tombstoned rows and reposts have an empty search_text so they never match anyway;
    # the explicit filter keeps deleted content out for certain.
    return await search(session, Review, q, extra_where=[Review.is_deleted.is_(False)], **kw)


async def search_users(session: AsyncSession, q: str, **kw) -> list:
    return await search(
        session, User, q,
        extra_where=[User.is_active.is_(True), User.deleted_at.is_(None)],
        **kw,
    )
