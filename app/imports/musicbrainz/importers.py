from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.genre import ArtistGenresOrdered, MusicGenre, ProjectGenresOrdered, SongGenresOrdered
from app.services.popularity import sync_link_rows
from app.models.media import Cover, CoverStatus
from app.models.mixins import build_search_text
from app.models.music import Label, Project, ProjectArtist, ProjectSong, Song, SongArtist
from app.models.artist import Artist
from app.models.tasks import ImportState, ImportTaskStatus, ImportTaskType, UnresolvedImportTask
from app.imports.musicbrainz.constants import (
    MAX_GENRES_PER_ENTITY,
    MIN_TAG_VOTE_COUNT,
    SKIP_ARTIST_TYPE_NAMES,
)


# Parsed rows from the mirror, ready to upsert

@dataclass
class ParsedArtist:
    mbid: str
    int_id: int
    name: str
    begin_date: str | None
    type_name: str | None
    gender: str | None = None
    origin: str = ""                       # country/area name from the mirror
    links: dict[str, str] = field(default_factory=dict)  # streaming + social columns


@dataclass
class ParsedRecording:
    mbid: str
    int_id: int
    name: str
    length: int | None
    isrc: str | None            # canonical (lexicographically smallest); None if none
    artist_credit_id: int
    is_video: bool
    release_date: str = ""      # earliest album first-release date this song appears on
    links: dict[str, str] = field(default_factory=dict)  # streaming columns
    isrcs: list[str] = field(default_factory=list)        # full ISRC set (Apple lookups)
    search_text: str = ""       # title + artist names, for Postgres FTS
    work_mbid: str | None = None  # MusicBrainz work, when exactly one; search dedupes on it


@dataclass
class ParsedTrack:
    recording_int_id: int
    position: int
    disc_number: int
    name: str                   # track-level name override (or recording name)
    length: int | None


@dataclass
class ParsedProject:
    release_group_mbid: str
    release_mbid: str
    title: str
    project_type: str           # "ALBUM" / "EP" / "SINGLE"
    release_date: str | None
    artist_credit_id: int
    label_name: str | None          # only used to upsert the Label row, never stored on the project
    label_mbid: str | None = None   # MusicBrainz gid of that label; keys the labels row
    barcode: str | None = None              # UPC/EAN from chosen release (Apple album lookups)
    expected_track_count: int | None = None  # declared tracklist length (None = unknown)
    links: dict[str, str] = field(default_factory=dict)  # streaming columns
    tracks: list[ParsedTrack] = field(default_factory=list)
    search_text: str = ""       # title + artist names, for Postgres FTS
    secondary_types: list[str] = field(default_factory=list)  # MB: "Compilation", "Live", ...



# Skip-unchanged writes
#
# A dump refresh re-derives every album any of its rows touched, and most of those albums
# have not actually changed. Rewriting them anyway was the dominant cost of a refresh: every
# rewrite is a new tuple, a dead one for autovacuum, and an update of every index on the row
# (measured: ~10% dead tuples on songs/projects after one run). These helpers make a no-op
# cost a lookup instead of a write.


def _only_if_changed(stmt, table, keys):
    """WHERE clause for ON CONFLICT DO UPDATE: true only if some column would change.

    When it is false Postgres skips the update entirely - no new tuple, no index writes - and
    RETURNING yields no row, which the callers treat as "unchanged".
    """
    return or_(*[table.c[k].is_distinct_from(stmt.excluded[k]) for k in keys])


async def _upsert_returning(session, model, stmt, key_col, key_val) -> tuple[int, bool]:
    """Run an insert ... on conflict do update ... where changed; return (id, changed)."""
    row_id = (await session.execute(stmt.returning(model.id))).scalar_one_or_none()
    if row_id is not None:
        return row_id, True
    row_id = (await session.execute(
        select(model.id).where(key_col == key_val)
    )).scalar_one()
    return row_id, False


# Genre upsert

async def upsert_label(
    session: AsyncSession, mbid: str, name: str, cache: dict[str, int]
) -> int:
    """Insert-or-update the label and return its id (cache is shared across the batch).

    Keyed on the MusicBrainz gid, never the name: a rename must land on the existing row,
    otherwise every album on that label would need re-deriving to pick up the new name -
    the exact fan-out the labels table exists to remove.
    """
    if mbid in cache:
        return cache[mbid]

    stmt = pg_insert(Label).values(musicbrainz_id=mbid, name=name)
    stmt = stmt.on_conflict_do_update(
        index_elements=["musicbrainz_id"], set_={"name": name},
        where=_only_if_changed(stmt, Label.__table__, ["name"]),
    )
    label_id, _ = await _upsert_returning(session, Label, stmt, Label.musicbrainz_id, mbid)
    cache[mbid] = label_id
    return label_id


async def upsert_genre(session: AsyncSession, title: str, cache: dict[str, int]) -> int:
    """Insert the genre if missing and return its id (cache is shared across the batch)."""
    if title in cache:
        return cache[title]

    stmt = (
        pg_insert(MusicGenre)
        .values(title=title)
        .on_conflict_do_nothing(index_elements=["title"])
    )
    await session.execute(stmt)
    # DO NOTHING returns no row on conflict, so re-fetch
    result = await session.execute(select(MusicGenre.id).where(MusicGenre.title == title))
    genre_id = result.scalar_one()
    cache[title] = genre_id
    return genre_id


async def upsert_entity_genres(
    session: AsyncSession,
    entity_type: Literal["artist", "project", "song"],
    entity_id: int,
    tags: list[tuple[str, int]],   # [(tag_name, vote_count), ...]
    genre_cache: dict[str, int],
) -> bool:
    """Replace an entity's genres with its top-voted tags. Returns True if they changed.

    Compares first: rewriting an identical list deletes and reinserts every junction row and
    its indexes, which on a refresh was almost always the case.
    """
    qualified = sorted(
        [(name, cnt) for name, cnt in tags if cnt >= MIN_TAG_VOTE_COUNT],
        key=lambda x: -x[1],
    )[:MAX_GENRES_PER_ENTITY]

    JunctionModel, fk_field = {
        "artist":  (ArtistGenresOrdered, "artist_id"),
        "project": (ProjectGenresOrdered, "project_id"),
        "song":    (SongGenresOrdered, "song_id"),
    }[entity_type]
    fk = getattr(JunctionModel, fk_field)

    wanted = [await upsert_genre(session, name, genre_cache) for name, _ in qualified]
    current = list((await session.execute(
        select(JunctionModel.genre_id).where(fk == entity_id).order_by(JunctionModel.position)
    )).scalars())
    if current == wanted:
        return False

    await session.execute(delete(JunctionModel).where(fk == entity_id))
    for pos, genre_id in enumerate(wanted, start=1):
        session.add(JunctionModel(**{fk_field: entity_id, "genre_id": genre_id, "position": pos}))
    # Fresh link rows start at 0; a re-imported entity may already carry a score.
    await session.flush()
    await sync_link_rows(session, f"{entity_type}s", entity_id)
    return True


# Artist upsert

async def upsert_artist(session: AsyncSession, parsed: ParsedArtist) -> tuple[int, bool] | None:
    """Upsert an artist by MBID. Returns (id, changed), or None for skipped artist types."""
    if parsed.type_name in SKIP_ARTIST_TYPE_NAMES:
        return None

    search_text = build_search_text(parsed.name)
    values: dict = {
        "musicbrainz_id": parsed.mbid,
        "name": parsed.name,
        "birthdate": parsed.begin_date,
        "picture": "",
        "origin": parsed.origin or "",
        "gender": parsed.gender,
        "search_text": search_text,
    }
    # on conflict only set optional fields when present, so we don't blank curated data
    set_: dict = {"name": parsed.name, "search_text": search_text}
    if parsed.begin_date:
        set_["birthdate"] = parsed.begin_date
    if parsed.origin:
        set_["origin"] = parsed.origin
    if parsed.gender:
        set_["gender"] = parsed.gender
    for col, url in parsed.links.items():
        if url:
            values[col] = url
            set_[col] = url

    stmt = pg_insert(Artist).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["musicbrainz_id"], set_=set_,
        where=_only_if_changed(stmt, Artist.__table__, set_),
    )
    return await _upsert_returning(session, Artist, stmt, Artist.musicbrainz_id, parsed.mbid)


# Song upsert

async def upsert_song(
    session: AsyncSession,
    parsed: ParsedRecording,
    existing_isrc_map: dict[str, int],  # isrc -> song.id, pre-fetched for the batch
) -> tuple[int, bool]:
    """Upsert a song, deduping by merged-away MBID, then ISRC, then MBID.

    Returns (id, changed). Logs genuine ISRC collisions, once per pair.
    """
    from sqlalchemy import update as sa_update
    from app.services.song_merge import merged_song_for_recording

    # An admin-approved merge deleted this recording's row and folded it into another song.
    # Its MBID is free again, so without this check the next dump sync would recreate the
    # loser and silently undo every merge. Checked first: it outranks ISRC and MBID.
    merged_into = await merged_song_for_recording(session, parsed.mbid)
    if merged_into is not None:
        return merged_into, False

    if parsed.isrc and parsed.isrc in existing_isrc_map:
        existing_id = existing_isrc_map[parsed.isrc]
        existing_mbid_row = await session.execute(
            select(Song.musicbrainz_id).where(Song.id == existing_id)
        )
        existing_mbid = existing_mbid_row.scalar_one_or_none()

        if existing_mbid and existing_mbid != parsed.mbid:
            # ISRC collision: reuse the existing row, log it for review. Once per pair: every
            # refresh re-derives the same albums, and logging again each time filled the
            # admin queue with duplicates of one collision.
            already = await session.scalar(
                select(UnresolvedImportTask.id).where(
                    UnresolvedImportTask.task_type == ImportTaskType.DEDUPLICATION,
                    UnresolvedImportTask.external_id == parsed.isrc,
                    UnresolvedImportTask.resolution_payload["new_recording_mbid"].as_string()
                    == parsed.mbid,
                ).limit(1)
            )
            if already is None:
                session.add(UnresolvedImportTask(
                    task_type=ImportTaskType.DEDUPLICATION,
                    external_id=parsed.isrc,
                    resolution_payload={
                        "new_recording_mbid": parsed.mbid,
                        "new_recording_title": parsed.name,
                        "existing_song_id": existing_id,
                        "existing_mbid": existing_mbid,
                        "isrc": parsed.isrc,
                    },
                    status=ImportTaskStatus.PENDING_ADMIN,
                    admin_note="ISRC collision detected during MusicBrainz import",
                ))
            return existing_id, False

        # same song by ISRC: update fields, link the MBID if it has none yet
        update_values: dict = {"title": parsed.name, "length": parsed.length or 0}
        if parsed.search_text:
            update_values["search_text"] = parsed.search_text
        if existing_mbid is None:
            update_values["musicbrainz_id"] = parsed.mbid
        if parsed.release_date:
            update_values["release_date"] = parsed.release_date
        if parsed.isrcs:
            update_values["isrcs"] = parsed.isrcs
        if parsed.work_mbid:
            update_values["work_mbid"] = parsed.work_mbid
        for col, url in parsed.links.items():  # links only when present
            if url:
                update_values[col] = url
        cols = Song.__table__.c
        res = await session.execute(
            sa_update(Song)
            .where(Song.id == existing_id,
                   or_(*[cols[k].is_distinct_from(v) for k, v in update_values.items()]))
            .values(**update_values)
        )
        changed = bool(res.rowcount)
        if changed and "release_date" in update_values:
            await sync_link_rows(session, "songs", existing_id)
        return existing_id, changed

    # ISRC not in DB (or recording has no ISRC) - upsert by MBID.
    values: dict = {
        "musicbrainz_id": parsed.mbid,
        "isrc": parsed.isrc,
        "isrcs": parsed.isrcs or None,
        "title": parsed.name,
        "length": parsed.length or 0,
        "release_date": parsed.release_date or "",
        "is_out": True,
        "search_text": parsed.search_text,
        "work_mbid": parsed.work_mbid,
    }
    conflict_set: dict = {
        "title": parsed.name,
        "length": parsed.length or 0,
        "search_text": parsed.search_text,
    }
    if parsed.release_date:  # don't blank an existing date
        conflict_set["release_date"] = parsed.release_date
    if parsed.isrcs:
        conflict_set["isrcs"] = parsed.isrcs
    # Only when the mirror gave us one, like release_date and isrcs above: a recording whose
    # work link was dropped upstream must not blank a work we already hold, or the song
    # would silently rejoin the title+artist dedup group it was pulled out of.
    if parsed.work_mbid:
        conflict_set["work_mbid"] = parsed.work_mbid
    # links only; Apple fields (preview, apple_music_id, ...) belong to enrichment
    for col, url in parsed.links.items():
        if url:
            values[col] = url
            conflict_set[col] = url

    stmt = pg_insert(Song).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["musicbrainz_id"], set_=conflict_set,
        where=_only_if_changed(stmt, Song.__table__, conflict_set),
    )
    return await _upsert_returning(session, Song, stmt, Song.musicbrainz_id, parsed.mbid)


# Project upsert

async def upsert_project(
    session: AsyncSession, parsed: ParsedProject, label_cache: dict[str, int] | None = None
) -> tuple[int, bool]:
    """Upsert an album/EP/single, keyed on release_group_mbid. Returns (id, changed)."""
    valid_tracks = [t for t in parsed.tracks]
    total_length = sum(t.length or 0 for t in valid_tracks)

    # The project stores only the id. The name lives on the labels row, so a rename is one
    # UPDATE there and no album is touched at all.
    label_id = None
    if parsed.label_mbid and parsed.label_name:
        label_id = await upsert_label(
            session, parsed.label_mbid, parsed.label_name,
            label_cache if label_cache is not None else {},
        )

    values: dict = {
        "musicbrainz_id": parsed.release_mbid,
        "release_group_mbid": parsed.release_group_mbid,
        "title": parsed.title,
        "project_type": parsed.project_type,
        "secondary_types": parsed.secondary_types,
        "release_date": parsed.release_date or "",
        "number_of_songs": len(valid_tracks),
        "length": total_length,
        "label_id": label_id,
        "search_text": parsed.search_text,
    }
    set_: dict = {
        "musicbrainz_id": parsed.release_mbid,
        "title": parsed.title,
        "release_date": parsed.release_date or "",
        "number_of_songs": len(valid_tracks),
        "length": total_length,
        "label_id": label_id,
        "search_text": parsed.search_text,
        # Was missing, so an album MusicBrainz later marked "Compilation" or "Live" kept the
        # types it was first imported with.
        "secondary_types": parsed.secondary_types,
    }
    if parsed.barcode:
        values["barcode"] = parsed.barcode
        set_["barcode"] = parsed.barcode
    if parsed.expected_track_count is not None:  # don't blank a known value when unknown
        values["expected_track_count"] = parsed.expected_track_count
        set_["expected_track_count"] = parsed.expected_track_count
    for col, url in parsed.links.items():
        if url:
            values[col] = url
            set_[col] = url

    # MusicBrainz moved this release out of the group we first derived it for. Free it on that
    # album or the unique index fails the whole batch; that album takes another release when
    # its own group is next derived.
    await session.execute(
        update(Project)
        .where(Project.musicbrainz_id == parsed.release_mbid,
               Project.release_group_mbid != parsed.release_group_mbid)
        .values(musicbrainz_id=None)
    )
    stmt = pg_insert(Project).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["release_group_mbid"], set_=set_,
        where=_only_if_changed(stmt, Project.__table__, set_),
    )
    project_id, changed = await _upsert_returning(
        session, Project, stmt, Project.release_group_mbid, parsed.release_group_mbid
    )
    # The artist link rows mirror release_date for the "newest first" lists.
    if changed:
        await sync_link_rows(session, "projects", project_id)
    return project_id, changed


# Cover upsert

async def upsert_cover(
    session: AsyncSession,
    project_id: int,
    image_url: str,
    colors: dict[str, str],
) -> int:
    """Upsert a project's primary cover (position 1). `colors` holds the 12 Cover color columns."""
    stmt = (
        pg_insert(Cover)
        .values(
            content_type="projects",
            object_id=project_id,
            image=image_url,
            position=1,
            status=CoverStatus.APPROVED,
            **colors,
        )
        .on_conflict_do_update(
            index_elements=["content_type", "object_id", "position"],
            set_={"image": image_url, **colors},
        )
        .returning(Cover.id)
    )
    result = await session.execute(stmt)
    return result.scalar_one()


# Junction upserts (delete-then-reinsert within the same transaction)

def _dedupe_ordered(ids: list[int]) -> list[int]:
    """First occurrence wins, order preserved.

    A MusicBrainz artist credit may name the same artist more than once (7,854 credits do),
    e.g. a collaboration crediting one act twice. Inserting the list as-is violates the
    (project_id, artist_id) / (song_id, artist_id) unique constraints and kills the whole
    transaction - which is what silently stranded 103,426 songs on no album.
    """
    seen: set[int] = set()
    return [i for i in ids if not (i in seen or seen.add(i))]


async def upsert_project_artists(
    session: AsyncSession,
    project_id: int,
    artist_ids_ordered: list[int],
) -> bool:
    """Set an album's ordered artists. Returns True if they changed (compares first)."""
    wanted = _dedupe_ordered(artist_ids_ordered)
    current = list((await session.execute(
        select(ProjectArtist.artist_id).where(ProjectArtist.project_id == project_id)
        .order_by(ProjectArtist.position)
    )).scalars())
    if current == wanted:
        return False
    await session.execute(
        delete(ProjectArtist).where(ProjectArtist.project_id == project_id)
    )
    for pos, artist_id in enumerate(wanted, start=1):
        session.add(ProjectArtist(project_id=project_id, artist_id=artist_id, position=pos))
    await session.flush()
    await sync_link_rows(session, "projects", project_id)
    return True


async def upsert_song_artists(
    session: AsyncSession,
    song_id: int,
    artist_ids_ordered: list[int],
) -> bool:
    """Set a song's ordered artists. Returns True if they changed (compares first)."""
    wanted = _dedupe_ordered(artist_ids_ordered)
    current = list((await session.execute(
        select(SongArtist.artist_id).where(SongArtist.song_id == song_id)
        .order_by(SongArtist.position)
    )).scalars())
    if current == wanted:
        return False
    await session.execute(
        delete(SongArtist).where(SongArtist.song_id == song_id)
    )
    for pos, artist_id in enumerate(wanted, start=1):
        session.add(SongArtist(song_id=song_id, artist_id=artist_id, position=pos))
    await session.flush()
    await sync_link_rows(session, "songs", song_id)
    return True


async def upsert_project_songs(
    session: AsyncSession,
    project_id: int,
    entries: list[tuple[int, int, int]],  # [(song_id, position, disc_number)]
) -> bool:
    """Set an album's tracklist. Returns True if it changed (compares first)."""
    current = sorted(tuple(r) for r in (await session.execute(
        select(ProjectSong.song_id, ProjectSong.position, ProjectSong.disc_number)
        .where(ProjectSong.project_id == project_id)
    )).all())
    if current == sorted(entries):
        return False
    await session.execute(
        delete(ProjectSong).where(ProjectSong.project_id == project_id)
    )
    for song_id, position, disc_number in entries:
        session.add(ProjectSong(
            project_id=project_id,
            song_id=song_id,
            position=position,
            disc_number=disc_number,
        ))
    return True


# ImportState helpers

async def ensure_import_state(session: AsyncSession) -> ImportState:
    """Return (or create) the singleton ImportState row."""
    row = await session.get(ImportState, 1)
    if row is None:
        row = ImportState(id=1)
        session.add(row)
        await session.flush()
    return row
