"""Keeping the Meilisearch index in step with Postgres.

Everything here is *sync-by-id*: given some ids, make the index match the database. A row
that is present and visible gets upserted; a row that was deleted or is no longer visible
gets its document removed. One operation covers create, edit and delete, so a caller never
has to work out which case it is - and cannot get it wrong. That matters most for the
paths that remove things: a document left behind for a deleted row still ranks, then
hydrates from Postgres to nothing, so the user sees a blank result.

Two very different write patterns feed this:

  * **User actions** (a post written or deleted, a display name changed) arrive one at a
    time at human rate, and go through Celery tasks in app.workers.search_tasks.
  * **The biweekly MusicBrainz dump** rewrites tens of thousands of catalog rows at once.
    That rides the import path directly (import_tasks derives, then calls in here with the
    ids it just wrote), because fanning a dump out into per-row Celery messages would be
    absurd at this volume.

Postgres stays authoritative. The index is derived and rebuildable, so an indexing failure
must never fail the write that triggered it - hence the best_effort() wrapper for callers
that are in the middle of something more important.
"""
from __future__ import annotations

import logging
import os
from typing import Iterable

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, ProjectArtist, Song, SongArtist
from app.models.social import Review
from app.models.user import User
from app.search import meili

logger = logging.getLogger(__name__)

# content_type -> (model, artist junction, junction fk). None junction = no artist credits.
CATALOG_TARGETS: dict[str, tuple] = {
    "songs": (Song, SongArtist, "song_id"),
    "projects": (Project, ProjectArtist, "project_id"),
    "artists": (Artist, None, None),
    "music_videos": (MusicVideo, None, None),
    "performance_videos": (PerformanceVideo, None, None),
    "events": (Event, None, None),
    "event_series": (EventSeries, None, None),
}


# Deferred indexing for a bulk catalog refresh.
#
# A refresh drains for hours to days, and keeping the search box running for all of it costs
# more than the rest of the refresh. With SEARCH_INDEX_BACKLOG=1 and no MEILISEARCH_URL, the
# catalog ids that would have been pushed are recorded in this table instead, and
# scripts/reindex_backlog.py pushes them in one pass once the search box is back on. The table
# is created on first use and dropped by that script when it is empty - it only exists while
# a refresh is in flight.
BACKLOG_TABLE = "search_reindex_backlog"


def backlog_enabled() -> bool:
    return os.getenv("SEARCH_INDEX_BACKLOG") == "1" and not meili.enabled()


_backlog_ready = False


async def _record_backlog(content_type: str, ids: list[int]) -> None:
    global _backlog_ready
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        async with db.begin():
            if not _backlog_ready:
                await db.execute(text(
                    f"CREATE TABLE IF NOT EXISTS {BACKLOG_TABLE} ("
                    " content_type text NOT NULL, object_id bigint NOT NULL,"
                    " PRIMARY KEY (content_type, object_id))"
                ))
            await db.execute(
                text(f"INSERT INTO {BACKLOG_TABLE} (content_type, object_id)"
                     " SELECT :ct, unnest(CAST(:ids AS bigint[])) ON CONFLICT DO NOTHING"),
                {"ct": content_type, "ids": ids},
            )
    _backlog_ready = True


def title_column(model):
    """Artists, events and series carry `name`; songs, projects and videos carry `title`."""
    return model.name if hasattr(model, "name") else model.title


async def artist_names(
    db: AsyncSession, junction, fk: str | None, ids: list[int]
) -> dict[int, list[str]]:
    """Ordered artist names per entity, batch-loaded.

    Same shape as services.catalog.builders._song_artists, but names only: the builders also
    load covers, genres and review aggregates, none of which belong in a search document.
    """
    if junction is None or not ids:
        return {}
    col = getattr(junction, fk)
    rows = (await db.execute(
        select(col, Artist.name)
        .join(Artist, Artist.id == junction.artist_id)
        .where(col.in_(ids))
        .order_by(col, junction.position)
    )).all()
    out: dict[int, list[str]] = {}
    for entity_id, name in rows:
        out.setdefault(entity_id, []).append(name)
    return out


async def sync_catalog(db: AsyncSession, content_type: str, ids: Iterable[int]) -> tuple[int, int]:
    """Make the catalog index match Postgres for these ids. Returns (upserted, removed).

    Ids that no longer exist in Postgres have their documents deleted - that is what keeps a
    merged-away song (services.song_merge deletes the loser row) from lingering as a hit.
    """
    ids = list(dict.fromkeys(ids))
    if ids and backlog_enabled():
        await _record_backlog(content_type, ids)
        return (0, 0)
    if not ids or not meili.enabled():
        return (0, 0)
    model, junction, fk = CATALOG_TARGETS[content_type]
    title = title_column(model)

    # Only songs carry a work, and it changes their dedup key, so it has to be selected
    # here rather than defaulted - a doc rebuilt without it would silently fall back to
    # title+artist and start colliding with the artist's other song of the same name.
    work = getattr(model, "work_mbid", None)
    columns = [model.id, title, model.popularity_score] + ([work] if work is not None else [])
    rows = (await db.execute(select(*columns).where(model.id.in_(ids)))).all()
    found = [r[0] for r in rows]
    names = await artist_names(db, junction, fk, found)

    docs = [
        meili.build_catalog_doc(content_type, row[0], row[1], names.get(row[0], ()),
                                popularity_score=row[2],
                                work_mbid=row[3] if work is not None else None)
        for row in rows
    ]
    gone = [meili.catalog_doc_id(content_type, i) for i in set(ids) - set(found)]

    await meili.add_documents(meili.CATALOG_INDEX, docs)
    await meili.delete_documents(meili.CATALOG_INDEX, gone)
    return (len(docs), len(gone))


async def sync_users(db: AsyncSession, ids: Iterable[int]) -> tuple[int, int]:
    """Make the users index match Postgres. Deactivated and soft-deleted accounts are removed.

    Removal is not optional here: DELETE /users/me makes an account inaccessible immediately,
    so leaving it searchable for the 30-day purge window would expose a profile the owner has
    already deleted.
    """
    ids = list(dict.fromkeys(ids))
    if not ids or not meili.enabled():
        return (0, 0)
    users = (await db.execute(select(User).where(User.id.in_(ids)))).scalars().all()
    keep = [u for u in users if meili.is_indexable_user(u)]
    docs = [meili.build_user_doc(u) for u in keep]
    gone = list(set(ids) - {u.id for u in keep})

    await meili.add_documents(meili.USERS_INDEX, docs)
    await meili.delete_documents(meili.USERS_INDEX, gone)
    return (len(docs), len(gone))


async def sync_posts(db: AsyncSession, ids: Iterable[int]) -> tuple[int, int]:
    """Make the posts index match Postgres. Deleted posts, tombstones and reposts are removed."""
    ids = list(dict.fromkeys(ids))
    if not ids or not meili.enabled():
        return (0, 0)
    reviews = (await db.execute(select(Review).where(Review.id.in_(ids)))).scalars().all()
    keep = [r for r in reviews if meili.is_indexable_post(r)]
    docs = [meili.build_post_doc(r) for r in keep]
    gone = list(set(ids) - {r.id for r in keep})

    await meili.add_documents(meili.POSTS_INDEX, docs)
    await meili.delete_documents(meili.POSTS_INDEX, gone)
    return (len(docs), len(gone))


async def best_effort(coro) -> None:
    """Await an indexing call, swallowing failures with a log line.

    For callers whose real job is something else - deriving the catalog from a dump, saving
    a user's post. The index is rebuildable from Postgres; the write that triggered this is
    not. Do NOT use this on the deletion paths, where a dropped call leaves deleted content
    searchable: those go through Celery tasks that retry.
    """
    if not meili.enabled() and not backlog_enabled():
        coro.close()   # never awaited, so close it rather than leak a pending coroutine
        return
    try:
        await coro
    except meili.MeiliError:
        logger.warning("search indexing failed; index will drift until reconciled",
                       exc_info=True)
