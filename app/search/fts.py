"""Postgres full-text + trigram search over the searchable models.

Every model carries a `search_text` column with a GIN tsvector index (FTS) plus a GIN
trigram index on immutable_unaccent(search_text) (fuzzy).

Two-phase, for speed on the multi-million-row catalog tables:
  1. Prefix FTS (`word:*`) - fast and handles both full and still-being-typed words.
  2. Trigram word_similarity - only as a typo fallback, run when phase 1 is thin.
Running the trigram on every search (the old behavior) cost ~1s/table because the GIN
trigram scan touches huge posting lists; the prefix FTS path is index-bound and cheap.
"""
from __future__ import annotations

import re

from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.models.social import Review
from app.models.user import User
from app.search import meili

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

# How many rows of a type may appear before every other matching type has had its turn.
#
# Without this a single type owns the page. Relevance ties are broken by popularity_score,
# and the catalog holds dozens of songs per title while a music video or event is one
# user-created row sitting at 0.0 - so "Abracadabra" put its music video at rank ~100,
# behind every same-named song and album. The numbers are a page of 20 split by how much of
# the catalog each type actually is: songs and albums dominate because they should, but they
# can no longer bury the rest.
MUSIC_QUOTA = {
    "songs": 6,
    "projects": 5,
    "artists": 2,
    "music_videos": 2,
    "performance_videos": 2,
    "events": 2,
    "event_series": 1,
}

# Only the MusicBrainz-derived types collapse near-duplicates. The catalog carries "Vogue"
# 26 times so a blended page wants one of them, but artists and the user-created types must
# not dedupe: two artists can share a name, and two events or performances sharing one are
# different rows, so collapsing would hide a row the user is looking for. This matches what
# the single-type pickers already do (see search_artists and _single_type).
_DEDUP_TYPES = {"songs", "projects"}

# Ceiling on hits pulled per type, so a deep offset cannot turn into an unbounded fetch.
_MAX_POOL_PER_TYPE = 200


# Meilisearch-backed catalog search.
#
# Postgres FTS stays below as the path taken when MEILISEARCH_URL is unset, so dev and tests
# need no service. It is not a runtime fallback: on a Meilisearch error the caller gets a 503
# rather than silently dropping onto the >30s query this replaces, which under load would
# turn a search outage into a database outage.


async def _catalog_ids(
    query: str, *, limit: int, offset: int, content_type: str | None = None,
    distinct: bool = True,
) -> list[tuple[str, int]]:
    """(content_type, id) pairs from the index, most relevant first."""
    hits = await meili.search(
        meili.CATALOG_INDEX, query, limit=limit, offset=offset,
        content_type=content_type,
        distinct="dedup_key" if distinct else None,
    )
    return [(h["content_type"], h["entity_id"]) for h in hits]


async def _rows_in_relevance_order(
    session: AsyncSession, model, ids: list[int], extra_where=None
) -> list:
    """Load rows by id and return them in the order the index ranked them.

    Postgres stays the source of truth for what is actually shown; the index only decides
    which rows and in what order. An id whose row has since disappeared is simply dropped.

    extra_where re-applies visibility rules at hydration. The index already excludes
    deleted/unverified rows, but indexing is asynchronous, so between a takedown and its
    document removal the index can still name a row that must not be shown. Filtering here
    means the database has the final say on visibility, never the index.
    """
    if not ids:
        return []
    stmt = select(model).where(model.id.in_(ids))
    for cond in extra_where or []:
        stmt = stmt.where(cond)
    rows = (await session.execute(stmt)).scalars().all()
    by_id = {r.id: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def _unaccent(value):
    return func.immutable_unaccent(value)


def _prefix_tsquery(query: str):
    """Build a prefix tsquery from raw input: each word becomes a `word:*` term, ANDed,
    so 'ariana gra' still matches 'ariana grande' mid-type. Tokens are alphanumeric runs
    (no to_tsquery operators can leak in); 1-char tokens stay exact to avoid pathological
    prefix expansion. Returns None when the query has no usable tokens."""
    tokens = re.findall(r"\w+", query, flags=re.UNICODE)
    if not tokens:
        return None
    terms = " & ".join(f"{t}:*" if len(t) >= 2 else t for t in tokens)
    # immutable_unaccent only strips accents from the lexemes; the :* and & survive.
    return func.to_tsquery("simple", _unaccent(terms))


def _fts_only(model, prefix_tsq):
    """Fast path: prefix full-text match, ranked by ts_rank."""
    return (
        model.search_vector.op("@@")(prefix_tsq),
        func.ts_rank(model.search_vector, prefix_tsq),
    )


def _with_fuzzy(model, prefix_tsq, qq):
    """Typo fallback: prefix FTS OR word_similarity (<%), ranked by ts_rank + word_similarity.
    word_similarity matches the query against a contiguous extent of the text, so it stays
    selective; plain similarity (%) matched a third of the catalog on common trigrams."""
    where, score = _fts_only(model, prefix_tsq)
    return (
        or_(where, qq.op("<%")(_unaccent(model.search_text))),
        score + func.word_similarity(qq, _unaccent(model.search_text)),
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
    """Search one model: prefix FTS first (fast), trigram typo-fallback only if that's thin."""
    prefix_tsq = _prefix_tsquery(query or "")
    if prefix_tsq is None:
        return []
    qq = _unaccent((query or "").strip())

    async def run(fuzzy: bool) -> list:
        where, score = (
            _with_fuzzy(model, prefix_tsq, qq) if fuzzy else _fts_only(model, prefix_tsq)
        )
        stmt = select(model).where(where)
        for cond in extra_where or []:
            stmt = stmt.where(cond)
        stmt = stmt.order_by(score.desc()).limit(limit).offset(offset)
        return list((await session.execute(stmt)).scalars())

    rows = await run(fuzzy=False)
    if len(rows) >= limit or offset > 0:
        return rows
    return await run(fuzzy=True)


async def _blended_catalog_ids(
    query: str, *, limit: int, offset: int
) -> list[tuple[str, int]]:
    """(content_type, id) across every music type, relevance-ordered but quota-merged.

    One filtered query per type in a single round trip, then merged in rounds: a type's
    first MUSIC_QUOTA[type] hits land in round 0, the next in round 1, and so on, with each
    round ordered by the engine's own relevance score. Because all seven queries hit the
    same index, those scores are directly comparable, so ordering within a round is the
    ranking Meilisearch would have produced anyway - the rounds only stop one type from
    taking every slot.

    Types with few or no hits simply contribute less to each round, so a query matching
    only songs still returns a full page of songs rather than a short one.
    """
    need = offset + limit
    per_type = min(need, _MAX_POOL_PER_TYPE)
    results = await meili.multi_search([
        {
            "indexUid": meili.CATALOG_INDEX,
            "q": query,
            "limit": per_type,
            "filter": f"content_type = {content_type}",
            # Needed to order a round: without it hits carry no cross-query comparable score.
            "showRankingScore": True,
            **({"distinct": "dedup_key"} if content_type in _DEDUP_TYPES else {}),
        }
        for content_type, _ in MUSIC_TARGETS
    ])

    ranked: list[tuple[int, float, str, int]] = []
    for (content_type, _), result in zip(MUSIC_TARGETS, results):
        quota = MUSIC_QUOTA.get(content_type, 1)
        for position, hit in enumerate(result.get("hits", [])):
            # Negated so a plain ascending sort puts the better score first.
            ranked.append(
                (position // quota, -hit.get("_rankingScore", 0.0),
                 content_type, hit["entity_id"])
            )
    # Sorting on (round, score) only: ties keep MUSIC_TARGETS order because the sort is
    # stable, which makes paging deterministic across requests.
    ranked.sort(key=lambda row: (row[0], row[1]))
    return [(content_type, entity_id) for _, _, content_type, entity_id in ranked[offset:need]]


async def search_music(
    session: AsyncSession, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> list[tuple[str, int]]:
    """Blended catalog search: (content_type, id) ranked across all music types."""
    if meili.enabled():
        return await _blended_catalog_ids(query, limit=limit, offset=offset)
    return await _search_music_postgres(session, query, limit=limit, offset=offset)


async def _search_music_postgres(
    session: AsyncSession, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> list[tuple[str, int]]:
    """The original in-database implementation. Prefix FTS first (one UNION ALL hitting each
    table's tsvector index), trigram typo-fallback if thin. Unusable at catalog size - a
    broad word takes >30s - which is why Meilisearch exists; kept for when it is unset."""
    prefix_tsq = _prefix_tsquery(query or "")
    if prefix_tsq is None:
        return []
    qq = _unaccent((query or "").strip())

    async def run(fuzzy: bool) -> list[tuple[str, int]]:
        branches = []
        for label, model in MUSIC_TARGETS:
            where, score = (
                _with_fuzzy(model, prefix_tsq, qq) if fuzzy else _fts_only(model, prefix_tsq)
            )
            branches.append(
                select(literal(label).label("type"), model.id.label("id"), score.label("score"))
                .where(where)
            )
        combined = union_all(*branches).subquery()
        stmt = (
            select(combined.c.type, combined.c.id)
            .order_by(combined.c.score.desc())
            .limit(limit)
            .offset(offset)
        )
        return [(t, i) for t, i in (await session.execute(stmt)).all()]

    rows = await run(fuzzy=False)
    if len(rows) >= limit or offset > 0:
        return rows
    return await run(fuzzy=True)


async def search_albums(session: AsyncSession, q: str, **kw) -> list:
    if meili.enabled():
        pairs = await _catalog_ids(q, content_type="projects", **kw)
        return await _rows_in_relevance_order(session, Project, [i for _, i in pairs])
    return await search(session, Project, q, **kw)


async def search_songs(session: AsyncSession, q: str, **kw) -> list:
    if meili.enabled():
        pairs = await _catalog_ids(q, content_type="songs", **kw)
        return await _rows_in_relevance_order(session, Song, [i for _, i in pairs])
    return await search(session, Song, q, **kw)


async def search_artists(session: AsyncSession, q: str, **kw) -> list:
    if meili.enabled():
        # No distinct here: the dedup key is title+artist, which for artists is just the
        # name, so it would collapse genuinely different artists who happen to share one.
        pairs = await _catalog_ids(q, content_type="artists", distinct=False, **kw)
        return await _rows_in_relevance_order(session, Artist, [i for _, i in pairs])
    return await search(session, Artist, q, **kw)


async def _single_type(session: AsyncSession, model, content_type: str, q: str, **kw) -> list:
    """One catalog type from the index, hydrated in relevance order.

    distinct is off for these. The dedup key is title + primary artist, which is right for
    songs - the catalog carries "Vogue" 26 times and a picker wants one of them - but wrong
    here: these tables are user-created, and two events or two performances sharing a name
    are different rows. Collapsing them would hide the very row the picker exists to find,
    since every one of these callers is asking "does this already exist?".
    """
    if meili.enabled():
        pairs = await _catalog_ids(q, content_type=content_type, distinct=False, **kw)
        return await _rows_in_relevance_order(session, model, [i for _, i in pairs])
    return await search(session, model, q, **kw)


async def search_music_videos(session: AsyncSession, q: str, **kw) -> list:
    return await _single_type(session, MusicVideo, "music_videos", q, **kw)


async def search_performances(session: AsyncSession, q: str, **kw) -> list:
    return await _single_type(session, PerformanceVideo, "performance_videos", q, **kw)


async def search_events(session: AsyncSession, q: str, **kw) -> list:
    return await _single_type(session, Event, "events", q, **kw)


async def search_event_series(session: AsyncSession, q: str, **kw) -> list:
    return await _single_type(session, EventSeries, "event_series", q, **kw)


# superseded reviews (a newer version exists) stay out of search; posts are always latest
_LIVE_POST = [Review.is_deleted.is_(False), Review.is_latest.is_(True)]
# Unverified accounts are excluded: they are provisional (pruned after
# UNVERIFIED_ACCOUNT_GRACE_HOURS) and a signup flood would otherwise fill search with junk
# profiles. Kept identical to meili.is_indexable_user so both backends agree.
_VISIBLE_USER = [
    User.is_active.is_(True),
    User.is_verified.is_(True),
    User.deleted_at.is_(None),
]


async def _index_ids(index: str, q: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0) -> list[int]:
    """Document ids from a non-catalog index, most relevant first. Those documents are keyed
    by the row's own id, unlike catalog docs which need a type prefix to stay unique."""
    hits = await meili.search(index, q, limit=limit, offset=offset)
    return [h["id"] for h in hits]


async def search_posts(session: AsyncSession, q: str, **kw) -> list:
    if meili.enabled():
        ids = await _index_ids(meili.POSTS_INDEX, q, **kw)
        return await _rows_in_relevance_order(session, Review, ids, _LIVE_POST)
    # Tombstoned rows and reposts have an empty search_text so they never match anyway;
    # the explicit filter keeps deleted content out for certain.
    return await search(session, Review, q, extra_where=_LIVE_POST, **kw)


async def search_users(session: AsyncSession, q: str, **kw) -> list:
    if meili.enabled():
        ids = await _index_ids(meili.USERS_INDEX, q, **kw)
        return await _rows_in_relevance_order(session, User, ids, _VISIBLE_USER)
    return await search(session, User, q, extra_where=_VISIBLE_USER, **kw)
