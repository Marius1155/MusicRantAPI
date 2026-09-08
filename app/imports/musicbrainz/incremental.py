"""Dump-based incremental sync: find what changed in the mirror since the last run.

After a fresh dump is loaded into the mirror, `collect_changes` maps every changed row back
to the affected release group / artist MBIDs (via `mirror_queries`), and the helpers here
handle the artist name-change propagation - the only artist edit that needs to touch the
catalog, since a name is the one artist field embedded in albums'/songs' search_text.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, update, update as sa_update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.models.artist import Artist
from app.models.mixins import build_search_text
from app.models.music import Label, Project, ProjectArtist, Song, SongArtist
from app.search import indexing

logger = logging.getLogger(__name__)


@dataclass
class ChangeSet:
    rg_mbids: set[str] = field(default_factory=set)
    artist_mbids: set[str] = field(default_factory=set)
    new_high_water: datetime | None = None


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def collect_changes(since: datetime) -> ChangeSet:
    """Detect release groups + artists changed since `since`, and the new high-water-mark."""
    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        rg_mbids = await mq.fetch_changed_release_group_mbids(mdb, since)
        artist_mbids = await mq.fetch_changed_artist_mbids(mdb, since)
        new_high_water = await mq.fetch_max_last_updated(mdb)
    return ChangeSet(rg_mbids=rg_mbids, artist_mbids=artist_mbids, new_high_water=new_high_water)


async def get_artist_names(mbids: list[str]) -> dict[str, str]:
    """Current app-DB name for each artist MBID (the prior state, before re-deriving)."""
    if not mbids:
        return {}
    names: dict[str, str] = {}
    async with async_session_factory() as session:
        for chunk in _chunks(mbids, 5000):
            rows = await session.execute(
                select(Artist.musicbrainz_id, Artist.name).where(Artist.musicbrainz_id.in_(chunk))
            )
            names.update({gid: name for gid, name in rows})
    return names


async def refresh_artist_search_text(renamed_mbids: list[str]) -> tuple[int, int]:
    """Recompute search_text on the albums/songs crediting these (renamed) artists.

    App-DB only - no mirror, no full re-derive. Returns (projects, songs) touched.
    """
    if not renamed_mbids:
        return (0, 0)

    async with async_session_factory() as session:
        artist_ids = list((await session.execute(
            select(Artist.id).where(Artist.musicbrainz_id.in_(renamed_mbids))
        )).scalars())
        if not artist_ids:
            return (0, 0)
        project_ids = list((await session.execute(
            select(ProjectArtist.project_id).where(ProjectArtist.artist_id.in_(artist_ids)).distinct()
        )).scalars())
        song_ids = list((await session.execute(
            select(SongArtist.song_id).where(SongArtist.artist_id.in_(artist_ids)).distinct()
        )).scalars())

    # The renamed artists' own documents are stale too - an artist doc is titled by `name`,
    # which is the field that just changed. _rebuild_search_text below reindexes the albums
    # and songs; nothing else would reindex the artists themselves.
    async with async_session_factory() as db:
        await indexing.best_effort(indexing.sync_catalog(db, "artists", artist_ids))

    for chunk in _chunks(project_ids, 500):
        await _rebuild_search_text(chunk, Project, ProjectArtist, "project_id")
    for chunk in _chunks(song_ids, 500):
        await _rebuild_search_text(chunk, Song, SongArtist, "song_id")
    return (len(project_ids), len(song_ids))


async def _rebuild_search_text(entity_ids: list[int], Model, Junction, fk: str) -> None:
    """Rebuild search_text = title + ordered artist names for a chunk of projects or songs."""
    async with async_session_factory() as session:
        async with session.begin():
            rows = await session.execute(
                select(Model.id, Model.title, Artist.name)
                .join(Junction, getattr(Junction, fk) == Model.id)
                .join(Artist, Artist.id == Junction.artist_id)
                .where(Model.id.in_(entity_ids))
                .order_by(Model.id, Junction.position)
            )
            by_id: dict[int, tuple[str, list[str]]] = {}
            for eid, title, name in rows:
                entry = by_id.setdefault(eid, (title, []))
                if name:
                    entry[1].append(name)
            updates = [
                {"id": eid, "search_text": build_search_text(title, *names)}
                for eid, (title, names) in by_id.items()
            ]
            if updates:
                await session.execute(update(Model), updates)

    # A rename changes the artist names embedded in these rows' search_text, so their search
    # documents are now stale. Same reason the Postgres column above is rebuilt; the index
    # just happens to live elsewhere. Best-effort - the catalog write already committed.
    if updates:
        content_type = "projects" if Model is Project else "songs"
        async with async_session_factory() as db:
            await indexing.best_effort(
                indexing.sync_catalog(db, content_type, [u["id"] for u in updates])
            )


async def derive_labels(mbids: list[str]) -> int:
    """Apply changed labels: upsert the row, and propagate a rename to its albums.

    This is what replaces the `label` branch of release-group change detection. That branch
    re-derived every album on a changed label - 538,969 of 1,088,374 release groups on the
    2026-09-07 run, half the work - to update one cached string. Here a rename is one UPDATE
    of the label plus one indexed UPDATE of the projects that point at it.

    Only the *name* propagates, because it is the only label attribute we store. A change to
    a label's area, type or founding date updates the labels row and touches nothing else,
    which is exactly the fan-out we wanted gone.

    Returns the number of projects whose cached name was corrected.
    """
    if not mbids:
        return 0

    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        rows = await mq.fetch_labels_by_mbid(mdb, mbids)
    if not rows:
        return 0

    touched = 0
    async with async_session_factory() as session:
        async with session.begin():
            for row in rows:
                gid, name = row["gid"], row["name"]
                label_id = await session.scalar(
                    pg_insert(Label)
                    .values(musicbrainz_id=gid, name=name)
                    .on_conflict_do_update(
                        index_elements=["musicbrainz_id"], set_={"name": name}
                    )
                    .returning(Label.id)
                )
                # Only the rows actually out of date, so a no-op label edit writes nothing.
                res = await session.execute(
                    sa_update(Project)
                    .where(Project.label_id == label_id, Project.record_label.is_distinct_from(name))
                    .values(record_label=name)
                )
                touched += res.rowcount or 0

    if touched:
        logger.info("labels: %d project(s) had their cached label name corrected", touched)
    return touched
