"""
Populate `songs.work_mbid` from the mirror, so search can tell "the same song again" from
"a different song with the same name".

Run this ONCE, after migration 0067, and **reindex songs afterwards** - `dedup_key` is baked
into each search document, so nothing changes for the user until the index is rebuilt.

    python scripts/backfill_song_works.py --check     # coverage only, no writes
    python scripts/backfill_song_works.py             # stage, then link

Two phases, and the split is the whole point:

  1. **stage** - stream (recording gid -> work gid) out of the mirror into a local staging
     table. Sequential on both ends, ~7.7M rows.
  2. **link**  - walk `songs` in **id ranges** and join the staging table.

Phase 2 must be an id RANGE, never a list of MBIDs. Joining 5,000 random uuids at a time
against 30M rows measured **410 rows/s**, because every row is a scattered index probe into
a cold heap; walking contiguous id ranges lets Postgres hash the staging table once and scan
songs in physical order. This is the same 30x lesson as scripts/backfill_labels.py, which is
why that one links `projects` by id range too - and it is easy to lose by keying the update
on the natural join column, which is exactly what happened here first time round.

**Scale the app DB up first.** Bundle it with a dump refresh, when it is already scaled up.

Only recordings linked to **exactly one** work are set. A medley links to several ("America
the Beautiful / Dixie Lullaby / Chicago"), and no single work identifies it, so picking one
would fold the medley into whichever song it picked. Those stay null and fall back to the
old title+artist key.

Link attributes are deliberately NOT filtered here, unlike scripts/detect_song_merges.py.
That script proposes *merges*, which rewrite ratings, so it only touches attribute-free
links; a live version is a different performance and deserves its own rating. This is only
deciding what to show once in a search result, where collapsing a tour recording into the
studio song is exactly what the user wants.

Both phases are idempotent and resumable: staging is keyed on the recording gid, and linking
skips rows that already hold the value.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select, text  # noqa: E402

from app.core.database import async_session_factory, mirror_session_factory  # noqa: E402
from app.models.artist import Artist  # noqa: E402
from app.models.music import Song, SongArtist  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_works")

MIRROR_RANGE = 200_000     # recording id RANGE per mirror read, never an id list
LINK_RANGE = 5_000_000     # song id RANGE per UPDATE; few large chunks, see link()
INSERT_CHUNK = 8_000        # 2 params each, well under the 32767 cap
STAGING = "song_work_staging"


async def _pairs_in_range(mdb, lo: int, hi: int) -> list[tuple[str, str]]:
    """(recording gid, work gid) for recordings in [lo, hi) linked to exactly one work."""
    rows = (await mdb.execute(text("""
        SELECT rec.gid::text AS rec, max(w.gid::text) AS work
          FROM l_recording_work lrw
          JOIN recording rec ON rec.id = lrw.entity0
          JOIN work w        ON w.id  = lrw.entity1
         WHERE lrw.entity0 >= :lo AND lrw.entity0 < :hi
         GROUP BY rec.gid
        -- a medley links to several works and none of them identifies it
        HAVING count(DISTINCT lrw.entity1) = 1
    """), {"lo": lo, "hi": hi})).all()
    return [(r.rec, r.work) for r in rows]


async def stage() -> int:
    """Stream (recording gid -> work gid) from the mirror into a local staging table.

    Kept in the app DB rather than in memory: 7.7M pairs is a lot of Python objects, and
    having them as a table is what lets the link phase hash-join instead of probing.
    """
    async with async_session_factory() as db:
        async with db.begin():
            await db.execute(text(f"""
                CREATE TABLE IF NOT EXISTS {STAGING} (
                    recording_mbid text PRIMARY KEY,
                    work_mbid      text NOT NULL
                )
            """))
        staged = await db.scalar(text(f"SELECT count(*) FROM {STAGING}")) or 0
        if staged:
            log.info("staging already holds %s pairs; continuing from there", f"{staged:,}")

    mirror_factory = mirror_session_factory()
    total, started = staged, time.time()
    async with mirror_factory() as mdb:
        await mdb.execute(text("SET statement_timeout = '3600000'"))
        max_rec = await mdb.scalar(text("SELECT max(entity0) FROM l_recording_work")) or 0
        for lo in range(0, max_rec + 1, MIRROR_RANGE):
            pairs = await _pairs_in_range(mdb, lo, lo + MIRROR_RANGE)
            if not pairs:
                continue
            async with async_session_factory() as db:
                async with db.begin():
                    # Postgres caps a statement at 32767 bind parameters and a range yields
                    # ~36k pairs, so this has to go in chunks however few statements we'd
                    # rather issue.
                    for k in range(0, len(pairs), INSERT_CHUNK):
                        chunk = pairs[k:k + INSERT_CHUNK]
                        values = ", ".join(f"(:r{j}, :w{j})" for j in range(len(chunk)))
                        params = {}
                        for j, (rec, work) in enumerate(chunk):
                            params[f"r{j}"], params[f"w{j}"] = rec, work
                        await db.execute(text(f"""
                            INSERT INTO {STAGING} (recording_mbid, work_mbid)
                            VALUES {values}
                            ON CONFLICT (recording_mbid) DO NOTHING
                        """), params)
            total += len(pairs)
            if lo % (MIRROR_RANGE * 20) == 0:
                rate = (total - staged) / max(time.time() - started, 1)
                log.info("staged %s pairs (recording id < %s of %s, %.0f rows/s)",
                         f"{total:,}", f"{lo + MIRROR_RANGE:,}", f"{max_rec:,}", rate)
    log.info("staging complete: %s pairs", f"{total:,}")
    return total


async def link() -> int:
    """Update songs from staging, in a few large id chunks.

    Chunk size is the whole trick. The join key is `musicbrainz_id`, so an id range on
    `songs` cannot restrict staging - Postgres hashes the song range and seq-scans all 7.7M
    staging rows once per chunk, and that is the right plan for a single chunk. It only goes
    wrong if there are many chunks: 84 chunks re-read staging 84 times (~92GB), which is the
    363 rows/s version of this script. Staging is 1.1GB, so ~9 chunks costs ~10GB of extra
    reads, which is nothing, and buys a progress line every few minutes.

    An earlier attempt resolved a song_id into staging first so the chunks could range on
    it. That was wasted work: it needed the same expensive join to populate, and the plan
    above does the job in one pass anyway.

    work_mem is raised because the instance default of 4MB makes the hash spill into dozens
    of batches; this is one short-lived connection on an 8GB box.
    """
    async with async_session_factory() as db:
        top = await db.scalar(select(func.max(Song.id))) or 0

    updated, started = 0, time.time()
    for lo in range(0, top + 1, LINK_RANGE):
        async with async_session_factory() as db:
            async with db.begin():
                await db.execute(text("SET statement_timeout = '7200000'"))
                await db.execute(text("SET LOCAL work_mem = '1GB'"))
                result = await db.execute(text(f"""
                    UPDATE songs SET work_mbid = t.work_mbid
                      FROM {STAGING} t
                     WHERE songs.musicbrainz_id = t.recording_mbid
                       AND songs.id >= :lo AND songs.id < :hi
                       AND songs.work_mbid IS DISTINCT FROM t.work_mbid
                """), {"lo": lo, "hi": lo + LINK_RANGE})
                updated += result.rowcount or 0
        rate = updated / max(time.time() - started, 1)
        log.info("linked %s song(s), id < %s of %s (%.0f rows/s, %.1f min elapsed)",
                 f"{updated:,}", f"{lo + LINK_RANGE:,}", f"{top:,}", rate,
                 (time.time() - started) / 60)
    log.info("done: %s songs given a work in %.1f min",
             f"{updated:,}", (time.time() - started) / 60)
    return updated


async def backfill(skip_stage: bool = False) -> None:
    if not skip_stage:
        await stage()
    await link()
    log.info("staging table %s kept; drop it once the reindex has run", STAGING)


async def check(artist: str | None = None) -> None:
    """Report coverage, and for one artist show what actually collapses."""
    async with async_session_factory() as db:
        await db.execute(text("SET statement_timeout = '300s'"))
        if artist is None:
            total = await db.scalar(select(func.count()).select_from(Song))
            with_work = await db.scalar(
                select(func.count()).select_from(Song).where(Song.work_mbid.isnot(None)))
            log.info("songs            : %s", f"{total:,}")
            log.info("  with a work    : %s (%.1f%%)",
                     f"{with_work:,}", 100.0 * with_work / max(total, 1))
            return

        rows = (await db.execute(
            select(Song.title, Song.work_mbid, func.count().over(
                partition_by=(func.lower(Song.title), Song.work_mbid)))
            .join(SongArtist, SongArtist.song_id == Song.id)
            .join(Artist, Artist.id == SongArtist.artist_id)
            .where(Artist.name == artist, SongArtist.position == 1)
            .order_by(func.lower(Song.title))
        )).all()
        groups: dict[tuple, int] = {}
        for title, work, _ in rows:
            groups[(title.lower(), work)] = groups.get((title.lower(), work), 0) + 1
        titles = {t for t, _ in groups}
        log.info("%s: %s song rows, %s distinct titles, %s groups after work-dedup",
                 artist, f"{len(rows):,}", f"{len(titles):,}", f"{len(groups):,}")
        for (title, work), n in sorted(groups.items()):
            if sum(1 for t, _ in groups if t == title) > 1 or n > 1:
                log.info("   %-38s work=%-38s rows=%d", title[:38], work or "(none)", n)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="report coverage, write nothing")
    ap.add_argument("--artist", help="with --check, show one artist's groupings")
    ap.add_argument("--skip-stage", action="store_true",
                    help="staging is already loaded; go straight to linking")
    args = ap.parse_args()

    if args.check or args.artist:
        asyncio.run(check(args.artist))
    else:
        asyncio.run(backfill(args.skip_stage))


if __name__ == "__main__":
    main()
