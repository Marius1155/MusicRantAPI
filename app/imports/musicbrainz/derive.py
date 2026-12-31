"""Derive our app schema (artists, songs, projects, …) from the MusicBrainz mirror."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import exc as sa_exc, select, update as sa_update

from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.imports.musicbrainz.constants import (
    INVALID_TRACK_TITLES,
    PRIMARY_TYPE_TO_PROJECT_TYPE,
    VIDEO_MEDIUM_FORMAT_NAMES,
    date_sort_key,
    iso_from_parts,
)
from app.imports.musicbrainz.importers import (
    ParsedArtist,
    ParsedProject,
    ParsedRecording,
    ParsedTrack,
    upsert_artist,
    upsert_entity_genres,
    upsert_project,
    upsert_project_artists,
    upsert_project_songs,
    upsert_song,
    upsert_song_artists,
)
from app.imports.musicbrainz.links import classify_artist_links, classify_music_links
from app.imports.musicbrainz.release_selector import (
    ReleaseCandidate,
    is_alternate_edition,
    select_best_release,
    standard_recordings,
    with_standard_recordings,
)
from app.models.mixins import build_search_text
from app.models.music import Project, Song
from app.models.tasks import ImportTaskStatus, ImportTaskType, UnresolvedImportTask

logger = logging.getLogger(__name__)


@dataclass
class DeriveResult:
    artist_ids: list[int] = field(default_factory=list)
    project_ids: list[int] = field(default_factory=list)
    song_ids: list[int] = field(default_factory=list)
    rg_to_project_id: dict[str, int] = field(default_factory=dict)
    # The subset that was really inserted or updated (row, artists, tracks or genres). Most of
    # a refresh is unchanged; only these need pushing to the search index.
    changed_artist_ids: set[int] = field(default_factory=set)
    changed_project_ids: set[int] = field(default_factory=set)
    changed_song_ids: set[int] = field(default_factory=set)


# Genre vocabulary is process-stable; fetch once per worker.
_genre_names_cache: set[str] | None = None


async def _get_genre_names(mdb) -> set[str]:
    global _genre_names_cache
    if _genre_names_cache is None:
        _genre_names_cache = await mq.fetch_genre_names(mdb)
    return _genre_names_cache


def _group(rows: list[dict], key: str) -> dict:
    out: dict = defaultdict(list)
    for r in rows:
        out[r[key]].append(r)
    return out


def _genre_tags(rows: list[dict], genre_names: set[str]) -> list[tuple[str, int]]:
    """Keep only tags that are curated MusicBrainz genres."""
    return [
        (r["tag_name"], r["count"])
        for r in rows
        if r["tag_name"] and r["tag_name"].lower() in genre_names
    ]


def _link_rows(rows: list[dict]) -> list[tuple[str | None, str | None]]:
    return [(r["url"], r["link_type"]) for r in rows]


# Bump when derivation or the importers change what they write from the same mirror rows,
# so every album is derived again once instead of being skipped on an old fingerprint.
FINGERPRINT_VERSION = 1


def _rg_fingerprint(rg, rel, secondary, first_iso, earliest, expected, label, tracks,
                    recording_detail, rec_isrc, rec_release_date, rec_works, credit_artists,
                    artist_detail, rg_tag_rows, rel_link_rows, rg_link_rows, rec_tags, rec_links,
                    art_tags, art_links, genre_names) -> str:
    """Hash of every mirror value the writes for one release group depend on."""
    def tags(rows):
        return sorted(_genre_tags(rows, genre_names))

    def links(rows):
        return sorted(_link_rows(rows), key=lambda x: (x[0] or "", x[1] or ""))

    def credit(cid):
        return [
            (a, artist_detail[a]["gid"], artist_detail[a]["name"],
             # artist_credit/position come from whichever credit was seen first in the batch
             sorted((k, str(v)) for k, v in artist_detail[a].items()
                    if k not in ("artist_credit", "position")),
             tags(art_tags.get(a, [])), links(art_links.get(a, [])))
            for a in credit_artists.get(cid, []) if a in artist_detail
        ]

    recs = []
    for vt in sorted(tracks, key=lambda x: (x["disc"], x["position"])):
        r = vt["recording"]
        d = recording_detail[r]
        recs.append((
            vt["position"], vt["disc"], vt["name"], vt["length"],
            d["gid"], d["name"], d["length"], rec_isrc.get(r), rec_release_date.get(r),
            rec_works.get(r), tags(rec_tags.get(r, [])), links(rec_links.get(r, [])),
            credit(d["artist_credit"]),
        ))
    doc = (
        FINGERPRINT_VERSION,
        rg["gid"], rg["name"], rg["primary_type"], sorted(secondary), first_iso,
        rel["gid"], rel.get("barcode"), earliest, expected, label,
        tags(rg_tag_rows), links(rel_link_rows + rg_link_rows),
        credit(rg["artist_credit"]), recs,
    )
    return hashlib.blake2b(json.dumps(doc, default=str).encode(), digest_size=16).hexdigest()


def _credit_names(credit_id: int, credit_artists: dict, artist_detail: dict) -> list[str]:
    """Ordered artist names for an artist_credit (for building search_text)."""
    return [
        artist_detail[a]["name"]
        for a in credit_artists.get(credit_id, [])
        if a in artist_detail and artist_detail[a].get("name")
    ]


# Postgres SQLSTATEs worth retrying: a concurrent shard grabbed the same rows, or the lock
# timed out. Anything else (a constraint or a bad value) will fail identically on every
# attempt, so retrying it just delays the recording.
_TRANSIENT_SQLSTATES = {"40001", "40P01", "55P03"}  # serialization, deadlock, lock_not_available
_PROJECT_TX_ATTEMPTS = 3


def _is_transient(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if code in _TRANSIENT_SQLSTATES:
        return True
    # Connection-level trouble (dropped socket, failover) - the write may simply not have
    # reached the server. IntegrityError/DataError deliberately do NOT land here.
    return isinstance(exc, (sa_exc.OperationalError, sa_exc.InterfaceError))


async def _record_project_write_failure(rg_mbids: list[str], exc: Exception) -> None:
    """Persist the release groups whose project write failed, so the gap is findable.

    Its own session: the one that raised is unusable. Best-effort - if even this fails we
    log and let the original error propagate, since losing the trace beats masking the cause.
    """
    if not rg_mbids:
        return
    try:
        async with async_session_factory() as session:
            async with session.begin():
                for gid in rg_mbids:
                    session.add(UnresolvedImportTask(
                        task_type=ImportTaskType.PROJECT_WRITE_FAILED,
                        external_id=gid,
                        resolution_payload={"error": f"{type(exc).__name__}: {exc}"[:2000]},
                        status=ImportTaskStatus.PENDING_ADMIN,
                        admin_note="Songs committed but the project write failed; re-derive this release group.",
                    ))
    except Exception:
        logger.exception("could not record project-write failure for %d release group(s)", len(rg_mbids))



async def _repoint_merged_entities(mdb, rg_mbids: list[str], recording_gids: list[str],
                                   swapped: dict[str, str] | None = None) -> None:
    """Move our rows onto the MBIDs MusicBrainz merged them into, before anything upserts.

    When MB merges two entities the loser's MBID becomes a redirect row. Our catalog still
    holds the loser, and the loser is gone from the mirror - so change detection can never
    return it and that row would freeze forever, while the winner matches nothing of ours and
    gets INSERTed as a duplicate. Kim Petras' "Detour" is the worked example: release group
    2161c783... was merged into 93eeb27b..., so a sync would have created a second album and
    stranded any reviews on the dead one.

    Re-pointing first means the ON CONFLICT in upsert_project / upsert_song lands on the row
    we already have, which keeps its id, its reviews and its history. It also repairs damage
    that already exists: the dead MBID never appears in a changed set, but the winner does,
    and deriving the winner drags our stale row forward.

    [swapped] is the same for recordings we replaced ourselves (a Dolby Atmos mix by the normal
    recording): a song imported from the Atmos edition becomes the normal one, reviews and all.
    """
    rg_redirects = await mq.fetch_release_group_redirects(mdb, rg_mbids)
    rec_redirects = {**(swapped or {}), **await mq.fetch_recording_redirects(mdb, recording_gids)}
    if not rg_redirects and not rec_redirects:
        return

    async with async_session_factory() as session:
        async with session.begin():
            for old, new in rg_redirects.items():
                # Only when the winner is not already ours. If we imported BOTH release
                # groups before MusicBrainz merged them, re-pointing the loser onto the
                # winner's MBID collides with the unique index on release_group_mbid - which
                # is what failed 400 ledger items, because the raised IntegrityError takes
                # the whole batch down with it.
                #
                # Skipping leaves the loser as a stale duplicate album rather than merging
                # the two. That is deliberate: combining them means moving reviews and
                # ratings between projects, which is the destructive, admin-approved flow in
                # services.song_merge, not something a background sync should decide.
                taken = await session.scalar(
                    select(Project.id).where(Project.release_group_mbid == new).limit(1)
                )
                if taken is not None:
                    logger.info(
                        "not re-pointing %s -> %s: we already hold the winner as project %s "
                        "(both were imported before the merge; needs a manual merge)",
                        old, new, taken,
                    )
                    continue
                res = await session.execute(
                    sa_update(Project)
                    .where(Project.release_group_mbid == old)
                    .values(release_group_mbid=new)
                )
                if res.rowcount:
                    logger.info("re-pointed project %s -> %s (MusicBrainz merge)", old, new)
            for old, new in rec_redirects.items():
                # Only if the winner is not already ours, or the update would collide with
                # the unique index on songs.musicbrainz_id.
                exists = await session.scalar(
                    select(Song.id).where(Song.musicbrainz_id == new).limit(1)
                )
                if exists is not None:
                    continue
                res = await session.execute(
                    sa_update(Song)
                    .where(Song.musicbrainz_id == old)
                    .values(musicbrainz_id=new)
                )
                if res.rowcount:
                    logger.info("re-pointed song %s -> %s", old, new)


async def derive_release_groups(rg_mbids: list[str]) -> DeriveResult:
    """Derive a batch of release groups from the mirror into the app DB."""
    result = DeriveResult()
    if not rg_mbids:
        return result

    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        rgs = await mq.fetch_release_groups(mdb, rg_mbids)
        if not rgs:
            return result
        rg_by_id = {r["id"]: r for r in rgs}
        rg_ids = list(rg_by_id)

        releases = await mq.fetch_official_releases(mdb, rg_ids)
        if not releases:
            return result
        rel_by_id = {r["id"]: r for r in releases}
        release_ids = list(rel_by_id)

        # Earliest release event per release (for the selection tiebreak + dates).
        earliest_date: dict[int, tuple] = {}
        for d in await mq.fetch_release_dates(mdb, release_ids):
            parts = (d["year"], d["month"], d["day"])
            if parts == (None, None, None):
                continue
            cur = earliest_date.get(d["release"])
            if cur is None or date_sort_key(*parts) < date_sort_key(*cur):
                earliest_date[d["release"]] = parts

        # "Compilation", "Live", "Soundtrack"... - what separates a greatest-hits package
        # from an artist's actual albums. Orthogonal to the primary type.
        rg_secondary: dict[int, list[str]] = defaultdict(list)
        for row in await mq.fetch_release_group_secondary_types(mdb, rg_ids):
            rg_secondary[row["rg_id"]].append(row["name"])

        rg_first_iso: dict[int, str] = {}
        for d in await mq.fetch_rg_first_release_dates(mdb, rg_ids):
            iso = iso_from_parts(d["year"], d["month"], d["day"])
            if iso:
                rg_first_iso[d["id"]] = iso

        # Non-video media -> disc numbers, plus each release's declared track count.
        medium_to_release: dict[int, int] = {}
        medium_disc: dict[int, int] = {}
        expected_by_release: dict[int, int] = defaultdict(int)
        for m in await mq.fetch_media(mdb, release_ids):
            if m["format"] and m["format"] in VIDEO_MEDIUM_FORMAT_NAMES:
                continue
            medium_to_release[m["id"]] = m["release"]
            medium_disc[m["id"]] = m["position"]
            expected_by_release[m["release"]] += m["track_count"] or 0

        # Valid tracks per release, plus recording detail.
        valid_tracks_by_release: dict[int, list[dict]] = defaultdict(list)
        recording_detail: dict[int, dict] = {}
        for t in await mq.fetch_tracks(mdb, list(medium_to_release)):
            rel = medium_to_release.get(t["medium"])
            if rel is None or t["is_data_track"] or t["rec_video"]:
                continue
            name = (t["track_name"] or t["rec_name"] or "").strip()
            # Both names, not just the track's. A song row stores the *recording* title, so a
            # track titled properly whose recording is "[unknown]" passed this check and still
            # created a junk song - which is how 302 of them existed despite being listed.
            if (name.lower() in INVALID_TRACK_TITLES
                    or (t["rec_name"] or "").strip().lower() in INVALID_TRACK_TITLES):
                continue
            valid_tracks_by_release[rel].append({
                "recording": t["recording"],
                "position": t["position"],
                "disc": medium_disc.get(t["medium"], 1),
                "name": name,
                "length": t["track_length"] if t["track_length"] is not None else t["rec_length"],
            })
            recording_detail.setdefault(t["recording"], {
                "gid": t["rec_gid"],
                "name": t["rec_name"],
                "length": t["rec_length"],
                "artist_credit": t["rec_artist_credit"],
                "comment": t["rec_comment"],
            })

        # Best release per group.
        releases_by_rg: dict[int, list[dict]] = defaultdict(list)
        for r in releases:
            releases_by_rg[r["release_group"]].append(r)

        # One song per song: where an album's editions hold both a normal and a Dolby Atmos /
        # 360 / clean recording of a track, every edition uses the normal one.
        swapped: dict[str, str] = {}
        for rel_list in releases_by_rg.values():
            rel_ids = [r["id"] for r in rel_list]
            standard = standard_recordings({
                t["recording"]: recording_detail[t["recording"]]
                for rel_id in rel_ids for t in valid_tracks_by_release.get(rel_id, [])
            })
            if not standard:
                continue
            for rel_id in rel_ids:
                before = valid_tracks_by_release.get(rel_id, [])
                after = with_standard_recordings(before, standard)
                valid_tracks_by_release[rel_id] = after
                expected_by_release[rel_id] -= len(before) - len(after)
            swapped.update({recording_detail[a]["gid"]: recording_detail[b]["gid"]
                            for a, b in standard.items()})

        chosen: dict[int, dict] = {}
        for rg_id, rel_list in releases_by_rg.items():
            candidates = []
            for r in rel_list:
                y, m, d = earliest_date.get(r["id"], (None, None, None))
                candidates.append(ReleaseCandidate(
                    int_id=r["id"], gid=r["gid"], release_group_int_id=rg_id,
                    artist_credit_id=r["artist_credit"],
                    date_year=y, date_month=m, date_day=d,
                    valid_track_count=len(valid_tracks_by_release.get(r["id"], [])),
                    is_alternate=is_alternate_edition(r["comment"]),
                ))
            best = select_best_release(candidates)
            if best is not None and best.valid_track_count > 0:
                chosen[rg_id] = rel_by_id[best.int_id]

        if not chosen:
            return result
        chosen_release_ids = [r["id"] for r in chosen.values()]

        # Recordings on chosen releases, and their song-level release dates.
        recording_ids: set[int] = set()
        rec_iso_candidates: dict[int, list[str]] = defaultdict(list)
        for rg_id, rel in chosen.items():
            rel_id = rel["id"]
            iso = rg_first_iso.get(rg_id) or iso_from_parts(*earliest_date.get(rel_id, (None, None, None)))
            for vt in valid_tracks_by_release.get(rel_id, []):
                recording_ids.add(vt["recording"])
                if iso:
                    rec_iso_candidates[vt["recording"]].append(iso)
        recording_ids = list(recording_ids)
        rec_release_date = {rid: min(isos) for rid, isos in rec_iso_candidates.items()}

        # Before anything upserts: drag any of our rows that MusicBrainz has since merged
        # onto the winning MBID, so the upserts below update them instead of inserting
        # duplicates beside them.
        await _repoint_merged_entities(
            mdb,
            [rg["gid"] for rg in rgs],
            [recording_detail[r]["gid"] for r in recording_ids if r in recording_detail],
            swapped,
        )

        # canonical ISRC = lexicographically smallest; keep the full set for Apple lookups
        _isrcs_seen: dict[int, list[str]] = defaultdict(list)
        for row in await mq.fetch_isrcs(mdb, recording_ids):
            _isrcs_seen[row["recording"]].append(row["isrc"])
        all_isrcs: dict[int, list[str]] = {r: sorted(set(v)) for r, v in _isrcs_seen.items()}
        canonical_isrc: dict[int, str] = {r: v[0] for r, v in all_isrcs.items() if v}

        # Artist credits (project- and song-level) -> ordered artists + detail.
        credit_ids: set[int] = {rg_by_id[rg_id]["artist_credit"] for rg_id in chosen}
        for rel_id in chosen_release_ids:
            for vt in valid_tracks_by_release.get(rel_id, []):
                credit_ids.add(recording_detail[vt["recording"]]["artist_credit"])

        credit_artists: dict[int, list[int]] = defaultdict(list)
        artist_detail: dict[int, dict] = {}
        for row in await mq.fetch_credit_artists(mdb, list(credit_ids)):
            credit_artists[row["artist_credit"]].append(row["artist_id"])
            artist_detail.setdefault(row["artist_id"], row)
        artist_ids = list(artist_detail)

        # (name, gid) per release. The name is cached on the project so reads need no join;
        # the gid is what upsert_project keys the labels row on.
        label_by_release: dict[int, tuple[str, str]] = {}
        for row in await mq.fetch_labels(mdb, chosen_release_ids):
            if row["label_mbid"]:
                label_by_release.setdefault(
                    row["release"], (row["label_name"], row["label_mbid"])
                )

        genre_names = await _get_genre_names(mdb)
        rg_tags = _group(await mq.fetch_release_group_tags(mdb, rg_ids), "entity_id")
        rec_tags = _group(await mq.fetch_recording_tags(mdb, recording_ids), "entity_id")
        art_tags = _group(await mq.fetch_artist_tags(mdb, artist_ids), "entity_id")

        rel_links = _group(await mq.fetch_release_url_links(mdb, chosen_release_ids), "entity_id")
        rg_links = _group(await mq.fetch_release_group_url_links(mdb, rg_ids), "entity_id")
        rec_links = _group(await mq.fetch_recording_url_links(mdb, recording_ids), "entity_id")
        rec_works = {r["entity_id"]: r["work_mbid"]
                     for r in await mq.fetch_recording_works(mdb, recording_ids)}
        art_links = _group(await mq.fetch_artist_url_links(mdb, artist_ids), "entity_id")

    # Fingerprint each album's mirror input; skip the ones that match what we derived last
    # time, so an unchanged album costs one indexed read instead of reading all its rows.
    rec_isrc = {r: (canonical_isrc.get(r), all_isrcs.get(r, [])) for r in recording_ids}
    fingerprints = {
        rg_id: _rg_fingerprint(
            rg_by_id[rg_id], rel, rg_secondary.get(rg_id, []), rg_first_iso.get(rg_id),
            earliest_date.get(rel["id"]), expected_by_release.get(rel["id"]),
            label_by_release.get(rel["id"]), valid_tracks_by_release.get(rel["id"], []),
            recording_detail, rec_isrc, rec_release_date, rec_works, credit_artists,
            artist_detail, rg_tags.get(rg_id, []), rel_links.get(rel["id"], []),
            rg_links.get(rg_id, []), rec_tags, rec_links, art_tags, art_links, genre_names,
        )
        for rg_id, rel in chosen.items()
    }
    if os.environ.get("DERIVE_IGNORE_FINGERPRINT") != "1":
        async with async_session_factory() as session:
            stored = dict((await session.execute(
                select(Project.release_group_mbid, Project.derive_fingerprint).where(
                    Project.release_group_mbid.in_([rg_by_id[i]["gid"] for i in chosen]))
            )).all())
        unchanged = [i for i in chosen if stored.get(rg_by_id[i]["gid"]) == fingerprints[i]]
        if unchanged:
            for i in unchanged:
                del chosen[i]
            if not chosen:
                return result
            # Only the recordings and artists the remaining albums still use.
            kept_recs: set[int] = set()
            for rel in chosen.values():
                kept_recs.update(vt["recording"] for vt in valid_tracks_by_release.get(rel["id"], []))
            recording_ids = [r for r in recording_ids if r in kept_recs]
            kept_credits = {rg_by_id[i]["artist_credit"] for i in chosen}
            kept_credits.update(recording_detail[r]["artist_credit"] for r in recording_ids)
            kept_artists = {a for c in kept_credits for a in credit_artists.get(c, [])}
            artist_detail = {a: d for a, d in artist_detail.items() if a in kept_artists}

    # Write into the app DB. Three short transactions (artists, then songs, then
    # projects) instead of one big one, so each releases its exclusive row locks
    # quickly - holding artist locks for a whole batch is what serialized workers.
    genre_cache: dict[str, int] = {}
    artist_int_to_db: dict[int, int] = {}
    rec_to_db: dict[int, int] = {}

    # Artists
    async with async_session_factory() as session:
        async with session.begin():
            for aid, row in artist_detail.items():
                parsed = ParsedArtist(
                    mbid=row["gid"], int_id=aid, name=row["name"],
                    begin_date=iso_from_parts(row["begin_year"], row["begin_month"], row["begin_day"]),
                    type_name=row["artist_type"],
                    gender=row["gender"],
                    origin=row["area_name"] or "",
                    links=classify_artist_links(_link_rows(art_links.get(aid, []))),
                )
                upserted = await upsert_artist(session, parsed)
                if upserted is None:
                    continue
                db_id, changed = upserted
                artist_int_to_db[aid] = db_id
                result.artist_ids.append(db_id)
                tags = _genre_tags(art_tags.get(aid, []), genre_names)
                if tags and await upsert_entity_genres(session, "artist", db_id, tags, genre_cache):
                    changed = True
                if changed:
                    result.changed_artist_ids.add(db_id)

    # Songs
    async with async_session_factory() as session:
        async with session.begin():
            batch_isrcs = [i for i in canonical_isrc.values() if i]
            existing_isrc_map: dict[str, int] = {}
            if batch_isrcs:
                res = await session.execute(
                    select(Song.isrc, Song.id).where(Song.isrc.in_(batch_isrcs))
                )
                existing_isrc_map = {isrc: sid for isrc, sid in res}

            batch_isrc_to_db: dict[str, int] = {}  # ISRCs already inserted in THIS batch
            for rec_id in recording_ids:
                d = recording_detail[rec_id]
                parsed_rec = ParsedRecording(
                    mbid=d["gid"], int_id=rec_id, name=d["name"], length=d["length"],
                    isrc=canonical_isrc.get(rec_id), artist_credit_id=d["artist_credit"],
                    is_video=False, release_date=rec_release_date.get(rec_id, ""),
                    links=classify_music_links(_link_rows(rec_links.get(rec_id, []))),
                    isrcs=all_isrcs.get(rec_id, []),
                    work_mbid=rec_works.get(rec_id),
                    search_text=build_search_text(
                        d["name"], *_credit_names(d["artist_credit"], credit_artists, artist_detail)
                    ),
                )
                # two recordings can share an ISRC; dedupe within the batch too
                if parsed_rec.isrc and parsed_rec.isrc in batch_isrc_to_db:
                    rec_to_db[rec_id] = batch_isrc_to_db[parsed_rec.isrc]
                    continue
                db_id, changed = await upsert_song(session, parsed_rec, existing_isrc_map)
                rec_to_db[rec_id] = db_id
                if parsed_rec.isrc:
                    batch_isrc_to_db[parsed_rec.isrc] = db_id
                result.song_ids.append(db_id)
                song_artist_dbids = [
                    artist_int_to_db[a]
                    for a in credit_artists.get(d["artist_credit"], [])
                    if a in artist_int_to_db
                ]
                if song_artist_dbids and await upsert_song_artists(session, db_id, song_artist_dbids):
                    changed = True
                tags = _genre_tags(rec_tags.get(rec_id, []), genre_names)
                if tags and await upsert_entity_genres(session, "song", db_id, tags, genre_cache):
                    changed = True
                if changed:
                    result.changed_song_ids.add(db_id)

    # Projects. Songs committed in the transaction above (the 3-way split is deliberate -
    # see CLAUDE.md, it keeps batches from serialising on the artist rows), so a failure
    # here strands them on no album. Record which release groups were lost, then re-raise:
    # swallowing it is what made this invisible until 103k orphan songs turned up.
    # Retried because a concurrent shard can deadlock us on shared rows; a constraint or bad
    # value is not retried (it would fail the same way three times) and is recorded instead.
    for attempt in range(1, _PROJECT_TX_ATTEMPTS + 1):
        try:
            # Per attempt, not per batch: upsert_label writes inside this transaction, so a
            # rollback takes those rows with it. A cache shared across attempts would hand
            # the retry label ids that no longer exist, and it would fail on the foreign key.
            label_cache: dict[str, int] = {}
            async with async_session_factory() as session:
                async with session.begin():
                    for rg_id, rel in chosen.items():
                        rg = rg_by_id[rg_id]
                        project_type = PRIMARY_TYPE_TO_PROJECT_TYPE.get(rg["primary_type"])
                        if not project_type:
                            continue
                        rel_id = rel["id"]
                        release_date = rg_first_iso.get(rg_id) or iso_from_parts(
                            *earliest_date.get(rel_id, (None, None, None))
                        )

                        track_entries: list[tuple[int, int, int]] = []
                        parsed_tracks: list[ParsedTrack] = []
                        seen_song_ids: set[int] = set()
                        for vt in sorted(
                            valid_tracks_by_release.get(rel_id, []),
                            key=lambda x: (x["disc"], x["position"]),
                        ):
                            song_db_id = rec_to_db.get(vt["recording"])
                            if song_db_id is None or song_db_id in seen_song_ids:
                                continue
                            seen_song_ids.add(song_db_id)
                            track_entries.append((song_db_id, vt["position"], vt["disc"]))
                            parsed_tracks.append(ParsedTrack(
                                recording_int_id=vt["recording"], position=vt["position"],
                                disc_number=vt["disc"], name=vt["name"], length=vt["length"],
                            ))

                        parsed_project = ParsedProject(
                            release_group_mbid=rg["gid"], release_mbid=rel["gid"], title=rg["name"],
                            project_type=project_type, release_date=release_date,
                            secondary_types=sorted(rg_secondary.get(rg_id, [])),
                            artist_credit_id=rg["artist_credit"],
                            label_name=(label_by_release.get(rel_id) or (None, None))[0],
                            label_mbid=(label_by_release.get(rel_id) or (None, None))[1],
                            barcode=(rel.get("barcode") or None),
                            expected_track_count=(expected_by_release.get(rel_id) or None),
                            links=classify_music_links(_link_rows(
                                rel_links.get(rel_id, []) + rg_links.get(rg_id, [])
                            )),
                            tracks=parsed_tracks,
                            search_text=build_search_text(
                                rg["name"], *_credit_names(rg["artist_credit"], credit_artists, artist_detail)
                            ),
                        )
                        project_db_id, changed = await upsert_project(session, parsed_project, label_cache)
                        result.project_ids.append(project_db_id)
                        result.rg_to_project_id[rg["gid"]] = project_db_id

                        proj_artist_dbids = [
                            artist_int_to_db[a]
                            for a in credit_artists.get(rg["artist_credit"], [])
                            if a in artist_int_to_db
                        ]
                        if proj_artist_dbids and await upsert_project_artists(
                                session, project_db_id, proj_artist_dbids):
                            changed = True
                        if track_entries and await upsert_project_songs(
                                session, project_db_id, track_entries):
                            changed = True
                        tags = _genre_tags(rg_tags.get(rg_id, []), genre_names)
                        if tags and await upsert_entity_genres(
                                session, "project", project_db_id, tags, genre_cache):
                            changed = True
                        if changed:
                            result.changed_project_ids.add(project_db_id)
                        # Not part of `changed`: storing a fingerprint changes nothing users see.
                        await session.execute(
                            sa_update(Project)
                            .where(Project.id == project_db_id,
                                   Project.derive_fingerprint.is_distinct_from(fingerprints[rg_id]))
                            .values(derive_fingerprint=fingerprints[rg_id])
                        )

            break
        except Exception as exc:
            if _is_transient(exc) and attempt < _PROJECT_TX_ATTEMPTS:
                delay = 0.5 * 2 ** (attempt - 1)
                logger.warning("projects tx attempt %d/%d failed (%s); retrying in %.1fs",
                               attempt, _PROJECT_TX_ATTEMPTS, type(exc).__name__, delay)
                await asyncio.sleep(delay)
                continue
            await _record_project_write_failure([rg_by_id[i]["gid"] for i in chosen], exc)
            raise

    return result


async def derive_artists(artist_mbids: list[str], only_changed: bool = False) -> list[int]:
    """
    Artist-only re-derivation (for incremental artist edits that don't touch their
    release groups). Refreshes core fields, links, and genres. Returns app artist ids -
    with only_changed, just the ones whose row or genres really changed.
    """
    db_ids: list[int] = []
    if not artist_mbids:
        return db_ids

    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        rows = await mq.fetch_artists_by_mbid(mdb, artist_mbids)
        if not rows:
            return db_ids
        artist_ids = [r["artist_id"] for r in rows]
        genre_names = await _get_genre_names(mdb)
        tags = _group(await mq.fetch_artist_tags(mdb, artist_ids), "entity_id")
        links = _group(await mq.fetch_artist_url_links(mdb, artist_ids), "entity_id")

    async with async_session_factory() as session:
        async with session.begin():
            genre_cache: dict[str, int] = {}
            for r in rows:
                aid = r["artist_id"]
                parsed = ParsedArtist(
                    mbid=r["gid"], int_id=aid, name=r["name"],
                    begin_date=iso_from_parts(r["begin_year"], r["begin_month"], r["begin_day"]),
                    type_name=r["artist_type"], gender=r["gender"], origin=r["area_name"] or "",
                    links=classify_artist_links(_link_rows(links.get(aid, []))),
                )
                upserted = await upsert_artist(session, parsed)
                if upserted is None:
                    continue
                db_id, changed = upserted
                gtags = _genre_tags(tags.get(aid, []), genre_names)
                if gtags and await upsert_entity_genres(session, "artist", db_id, gtags, genre_cache):
                    changed = True
                if changed or not only_changed:
                    db_ids.append(db_id)

    return db_ids
