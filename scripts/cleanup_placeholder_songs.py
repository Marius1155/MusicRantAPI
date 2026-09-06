#!/usr/bin/env python
"""
Delete songs whose title is a MusicBrainz placeholder, not a real title.

MusicBrainz uses bracketed style-guide placeholders for tracks with no title, no known
title, or no music on them. They are real MB rows but not songs: nobody searches for
"[untitled]", and they pad tracklists with noise. Kim Petras' "Detour" imported with five
of them interleaved between the real tracks.

Two import bugs let them in, both fixed in constants.py / derive.py:
  * `[untitled]` and `[data track]` were missing from INVALID_TRACK_TITLES.
  * The filter checked the *track* title while a song row stores the *recording* title, so a
    properly-titled track whose recording was "[unknown]" still created a junk song.

This removes what already landed. Only the four documented placeholders are touched -
hand-entered descriptive titles like [applause], [encore break] and [locked groove] are real
content on live albums and vinyl, and deciding about those is a product call.

    python scripts/cleanup_placeholder_songs.py              # report only, no writes
    python scripts/cleanup_placeholder_songs.py --execute    # delete

Safe to re-run; it is a no-op once clean. Run in-region.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.database import async_session_factory  # noqa: E402
from app.imports.musicbrainz.constants import INVALID_TRACK_TITLES  # noqa: E402
from app.search import indexing, meili  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cleanup_placeholders")

# The empty string and "?" are in INVALID_TRACK_TITLES too, but an empty title is a
# different problem and "?" can be a real title, so match only the bracketed placeholders.
TARGETS = sorted(t for t in INVALID_TRACK_TITLES if t.startswith("[") and t.endswith("]"))

BATCH = 5000


async def _report(db) -> int:
    rows = (await db.execute(text("""
        select s.title, count(*) n,
               count(*) filter (where r.id is not null) reviewed
        from songs s
        left join reviews r on r.content_type = 'songs' and r.object_id = s.id
        where lower(btrim(s.title)) = any(:titles)
        group by s.title order by n desc
    """), {"titles": TARGETS})).all()
    total = sum(r.n for r in rows)
    reviewed = sum(r.reviewed for r in rows)
    for r in rows:
        log.info("  %8d  %s%s", r.n, r.title, "  <- HAS REVIEWS" if r.reviewed else "")
    log.info("total: %d songs, %d with reviews", total, reviewed)
    if reviewed:
        log.warning("Some have reviews. They are skipped: a review must not lose its subject.")
    return total


async def main(execute: bool) -> None:
    log.info("placeholder titles: %s", ", ".join(TARGETS))
    async with async_session_factory() as db:
        total = await _report(db)
    if not total or not execute:
        log.info("report only - pass --execute to delete" if total else "nothing to do")
        return

    # Collect the ids in ONE pass. There is no index on lower(btrim(title)), so re-running
    # the predicate per batch would seq-scan 27M rows a dozen times over.
    async with async_session_factory() as db:
        # A reviewed placeholder is left alone: whatever it is, someone attached content to
        # it, and deleting it would orphan their review.
        all_ids = (await db.execute(text("""
            select s.id from songs s
            where lower(btrim(s.title)) = any(:titles)
              and not exists (select 1 from reviews r
                              where r.content_type = 'songs' and r.object_id = s.id)
        """), {"titles": TARGETS})).scalars().all()
    log.info("collected %d deletable id(s)", len(all_ids))

    deleted = 0
    for start in range(0, len(all_ids), BATCH):
        ids = all_ids[start:start + BATCH]
        async with async_session_factory() as db:
            # project_songs and song_artists go with the row via ON DELETE CASCADE.
            await db.execute(text("delete from songs where id = any(:ids)"), {"ids": ids})
            await db.commit()
            # Postgres no longer has these rows, so sync_catalog resolves them to document
            # deletions. Without this the index keeps ranking songs that no longer exist and
            # they hydrate to blank rows in search results.
            if meili.enabled():
                await indexing.best_effort(indexing.sync_catalog(db, "songs", ids))
        deleted += len(ids)
        log.info("deleted %d/%d", deleted, len(all_ids))

    log.info("removed %d placeholder song(s)", deleted)

    # Deleting rows leaves holes in project_songs.position, and the API serves position
    # straight to the client - the first run of this script left "Detour" displaying as
    # tracks 2, 3, 4, 6, 8. Closing the gaps belongs with the delete, not as a step someone
    # has to remember afterwards.
    log.info("closing the track-number gaps this left...")
    from scripts.renumber_project_tracks import find_broken, renumber  # noqa: E402

    broken = await find_broken()
    for i in range(0, len(broken), 500):
        await renumber(broken[i:i + 500])
    log.info("DONE: %d song(s) removed, %d project(s) renumbered", deleted, len(broken))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="actually delete (default: report)")
    asyncio.run(main(ap.parse_args().execute))
