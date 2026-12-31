#!/usr/bin/env python
"""
Propose merges for songs that are the same recording-by-the-same-artist duplicated in
MusicBrainz. Writes PENDING rows to song_merge_requests; it never merges anything.

Grouping key is **(work, primary artist)** — never work alone. One MusicBrainz work collects
every cover by every artist: the "Vogue" work has 108 recordings across 27 artists, so
work-only grouping would merge Madonna with a lullaby cover.

A pair is proposed only when **neither recording carries any attribute on its work link**.
MusicBrainz marks variants (live, medley, partial, instrumental, karaoke, demo, a cappella,
cover) as link attributes; any attribute at all means "this is a version", which is a
judgement call for a human rather than an automatic merge. 69.8% of work links are
attribute-free, so this stays useful while being conservative — and it needs no lookup
tables, which is why loading link_type/link_attribute_type was dropped from the plan.

    python scripts/detect_song_merges.py --artist "Madonna"          # dry run, one artist
    python scripts/detect_song_merges.py --artist "Madonna" --execute
    python scripts/detect_song_merges.py --all --execute              # catalogue-wide

Scale the DB up for --all; the micro throttles once its EBS burst drains.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, text  # noqa: E402

from app.core.database import async_session_factory, mirror_session_factory  # noqa: E402
from app.models.music import ProjectSong, Song, SongArtist  # noqa: E402
from app.models.artist import Artist  # noqa: E402
from app.models.social import MergeSource, MergeStatus, SongMergeRequest  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("detect_merges")

DURATION_TOLERANCE_MS = 2000   # same recording, different rounding
CHUNK = 20000


async def _groups_for_recordings(gids: list[str]) -> list[list[str]]:
    """(work, primary artist) groups holding >1 attribute-free recording, as MBID lists."""
    groups: dict[tuple[int, int], set[str]] = defaultdict(set)
    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        await mdb.execute(text("SET statement_timeout = '3600000'"))
        for i in range(0, len(gids), CHUNK):
            rows = await mdb.execute(text("""
                SELECT lrw.entity1 AS work, acn.artist AS artist, rec.gid::text AS rec
                  FROM recording rec
                  JOIN l_recording_work lrw ON lrw.entity0 = rec.id
                  JOIN artist_credit_name acn
                    ON acn.artist_credit = rec.artist_credit AND acn.position = 0
                 -- uuid = uuid[]: casting gid to text defeats recording_idx_gid
                 -- and turns this into a seq scan of 39M recordings
                 WHERE rec.gid = ANY(CAST(:g AS uuid[]))
                   -- any attribute means MusicBrainz considers this a variant
                   AND NOT EXISTS (SELECT 1 FROM link_attribute la WHERE la.link = lrw.link)
            """), {"g": gids[i:i + CHUNK]})
            for r in rows.all():
                groups[(r.work, r.artist)].add(r.rec)
    return [sorted(v) for v in groups.values() if len(v) > 1]


async def _all_group_chunks(chunk: int = 100_000):
    """Yield (work, artist) groups holding >1 attribute-free recording, chunked by work id.

    Inverted on purpose. Asking "all our songs -> their groups" would pull 27M rows into
    memory; asking the mirror for the groups first yields a far smaller candidate set, and
    walking it in work-id ranges keeps memory flat and gives progress to watch.
    """
    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        await mdb.execute(text("SET statement_timeout = '3600000'"))
        max_work = await mdb.scalar(text("SELECT max(entity1) FROM l_recording_work")) or 0
        for lo in range(0, max_work + 1, chunk):
            rows = await mdb.execute(text("""
                SELECT lrw.entity1 AS work, acn.artist AS artist,
                       array_agg(DISTINCT rec.gid::text) AS recs
                  FROM l_recording_work lrw
                  JOIN recording rec ON rec.id = lrw.entity0
                  JOIN artist_credit_name acn
                    ON acn.artist_credit = rec.artist_credit AND acn.position = 0
                 WHERE lrw.entity1 >= :lo AND lrw.entity1 < :hi
                   -- any attribute means MusicBrainz considers this a variant
                   AND NOT EXISTS (SELECT 1 FROM link_attribute la WHERE la.link = lrw.link)
                 GROUP BY 1, 2
                HAVING count(DISTINCT rec.id) > 1
            """), {"lo": lo, "hi": lo + chunk})
            groups = [r.recs for r in rows.all()]
            if groups:
                yield lo, max_work, groups


async def _songs_for_mbids(gids: list[str]) -> dict[str, dict]:
    """Our catalogue rows for these recording MBIDs (musicbrainz_id is unique-indexed)."""
    out: dict[str, dict] = {}
    async with async_session_factory() as session:
        await session.execute(text("SET statement_timeout = '3600000'"))
        for i in range(0, len(gids), CHUNK):
            batch = gids[i:i + CHUNK]
            rows = (await session.execute(
                select(Song.id, Song.musicbrainz_id, Song.length, Song.title, Song.isrc)
                .where(Song.musicbrainz_id.in_(batch))
            )).all()
            for r in rows:
                out[r.musicbrainz_id] = {"id": r.id, "length": r.length or 0,
                                         "title": r.title, "isrc": r.isrc, "projects": 0}
            ids = [v["id"] for v in out.values()]
            if ids:
                counts = await session.execute(text("""
                    SELECT song_id, count(*) AS n FROM project_songs
                     WHERE song_id = ANY(:ids) GROUP BY song_id"""), {"ids": ids})
                by_id = {v["id"]: v for v in out.values()}
                for song_id, n in counts.all():
                    by_id[song_id]["projects"] = n
    return out


async def _catalogue_songs(artist: str | None, limit: int | None) -> dict[str, dict]:
    """Our songs (MBID -> {id, length, projects}), optionally scoped to one artist."""
    async with async_session_factory() as session:
        await session.execute(text("SET statement_timeout = '3600000'"))
        stmt = (
            select(Song.id, Song.musicbrainz_id, Song.length, Song.title)
            .where(Song.musicbrainz_id.is_not(None))
        )
        if artist:
            stmt = stmt.join(SongArtist, SongArtist.song_id == Song.id).join(
                Artist, Artist.id == SongArtist.artist_id
            ).where(Artist.name == artist)
        if limit:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).all()

        by_mbid = {r.musicbrainz_id: {"id": r.id, "length": r.length or 0, "title": r.title,
                                 "projects": 0}
                   for r in rows}
        ids = [v["id"] for v in by_mbid.values()]
        for i in range(0, len(ids), CHUNK):
            counts = await session.execute(text("""
                SELECT song_id, count(*) AS n FROM project_songs
                 WHERE song_id = ANY(:ids) GROUP BY song_id"""), {"ids": ids[i:i + CHUNK]})
            by_id = {v["id"]: v for v in by_mbid.values()}
            for song_id, n in counts.all():
                by_id[song_id]["projects"] = n
    return by_mbid


_PUNCT = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
                       "\u2013": "-", "\u2014": "-", "\u00a0": " "})


def _normalize_title(title: str) -> str:
    """Case/punctuation-insensitive title key.

    Duration alone is not enough to tell duplicates from variants: two different remixes of
    one track routinely share a runtime ("Erotica (Underground club mix)" and "Erotica
    (Masters at Work dub)" are both 297000ms), and MusicBrainz often does not tag a remix as
    a variant on the work link. Real duplicates differ only in capitalisation or curly
    quotes, so requiring the normalised titles to match removes the false positives while
    keeping them.
    """
    return " ".join(title.translate(_PUNCT).casefold().split())


def _canonical(members: list[dict]) -> dict:
    """Most-placed song wins, then the one with an ISRC, then the lowest id.

    Deterministic on purpose: reruns must propose the same winner, or the pending-pair
    uniqueness check stops working.
    """
    return sorted(members, key=lambda m: (-m["projects"], 0 if m.get("isrc") else 1, m["id"]))[0]


def _split_candidates(members: list[dict]) -> list[list[dict]]:
    """Cluster members that share a normalised title AND agree on length within tolerance.

    Both conditions are required. Title alone would merge a 3-minute edit with a 7-minute
    12" mix that MusicBrainz titled identically; length alone merges distinct remixes.
    """
    by_title: dict[str, list[dict]] = defaultdict(list)
    for m in members:
        if m["length"] > 0:            # unknown length is not evidence of anything
            by_title[_normalize_title(m["title"])].append(m)

    clusters: list[list[dict]] = []
    for same_title in by_title.values():
        for m in sorted(same_title, key=lambda x: x["length"]):
            if clusters and clusters[-1][0] in same_title and \
                    m["length"] - clusters[-1][0]["length"] <= DURATION_TOLERANCE_MS:
                clusters[-1].append(m)
            else:
                clusters.append([m])
    return [c for c in clusters if len(c) > 1]


async def _existing_pairs(song_ids: list[int]) -> set[tuple[int, int]]:
    """Pairs already proposed or decided — a rejected pair must not come back every run."""
    if not song_ids:
        return set()
    async with async_session_factory() as session:
        rows = await session.execute(
            select(SongMergeRequest.winner_song_id, SongMergeRequest.loser_song_id)
            .where(SongMergeRequest.winner_song_id.in_(song_ids))
        )
        return {(w, l) for w, l in rows.all()} | {(l, w) for w, l in rows.all()}


def _proposals_for(groups, songs, sizes):
    """Turn (work, artist) groups into (winner, loser) pairs using our catalogue rows."""
    out = []
    for gids in groups:
        members = [{**songs[g], "mbid": g} for g in gids if g in songs]
        if len(members) < 2:
            continue
        for cluster in _split_candidates(members):
            sizes[len(cluster)] += 1
            winner = _canonical(cluster)
            out.extend((winner, m) for m in cluster if m["id"] != winner["id"])
    return out


async def _write(proposals, reason: str = "same work + artist, no variant attribute") -> tuple[int, int]:
    """Queue PENDING rows, skipping pairs already proposed or already decided."""
    if not proposals:
        return 0, 0
    seen = await _existing_pairs([w["id"] for w, _ in proposals])
    written = skipped = 0
    async with async_session_factory() as session:
        async with session.begin():
            for winner, loser in proposals:
                if (winner["id"], loser["id"]) in seen:
                    skipped += 1
                    continue
                seen.add((winner["id"], loser["id"]))
                session.add(SongMergeRequest(
                    winner_song_id=winner["id"], loser_song_id=loser["id"],
                    status=MergeStatus.PENDING, source=MergeSource.DETECTED,
                    note=f"{reason}, same title, "
                         f"lengths {winner['length']}ms / {loser['length']}ms",
                ))
                written += 1
    return written, skipped


async def main() -> None:
    ap = argparse.ArgumentParser()
    scope = ap.add_mutually_exclusive_group(required=True)
    scope.add_argument("--artist", help="only this artist's songs (exact name)")
    scope.add_argument("--all", action="store_true", help="the whole catalogue (slow)")
    ap.add_argument("--execute", action="store_true", help="write PENDING rows (default: report)")
    ap.add_argument("--limit", type=int, help="cap the songs considered (--artist only)")
    args = ap.parse_args()

    sizes: dict[int, int] = defaultdict(int)
    t0 = time.time()

    if args.all:
        total_props = total_written = total_skipped = 0
        async for lo, max_work, groups in _all_group_chunks():
            gids = sorted({g for grp in groups for g in grp})
            songs = await _songs_for_mbids(gids)
            proposals = _proposals_for(groups, songs, sizes)
            total_props += len(proposals)
            if args.execute:
                w, sk = await _write(proposals)
                total_written += w
                total_skipped += sk
            log.info("work ids %s-%s: %s groups, %s of their recordings in our catalogue, "
                     "%s proposal(s) [running total %s, %.0fs]",
                     f"{lo:,}", f"{max_work:,}", f"{len(groups):,}", f"{len(songs):,}",
                     f"{len(proposals):,}", f"{total_props:,}", time.time() - t0)
        log.info("clusters by size: %s", dict(sorted(sizes.items())))
        if args.execute:
            log.info("queued %s, skipped %s already proposed/decided",
                     f"{total_written:,}", f"{total_skipped:,}")
        else:
            log.info("DRY RUN - %s proposal(s) would be queued. Re-run with --execute.",
                     f"{total_props:,}")
        return

    songs = await _catalogue_songs(args.artist, args.limit)
    log.info("catalogue songs in scope: %s (%.0fs)", f"{len(songs):,}", time.time() - t0)
    if not songs:
        return
    groups = await _groups_for_recordings(sorted(songs))
    log.info("(work, artist) groups with >1 attribute-free recording: %s", f"{len(groups):,}")
    proposals = _proposals_for(groups, songs, sizes)
    if sizes:
        log.info("clusters by size: %s", dict(sorted(sizes.items())))
    log.info("merge proposals: %s", f"{len(proposals):,}")
    if not args.execute:
        for winner, loser in proposals[:10]:
            log.info("  would merge song %s -> %s", loser["id"], winner["id"])
        log.info("DRY RUN - nothing written. Re-run with --execute.")
        return
    written, skipped = await _write(proposals)
    log.info("queued %s proposal(s), skipped %s already proposed/decided",
             f"{written:,}", f"{skipped:,}")


# Guarded, unlike the sibling scripts: the clustering helpers are unit-tested
# (tests/test_merge_detection.py) and importing must not run the CLI.
if __name__ == "__main__":
    asyncio.run(main())
