#!/usr/bin/env python
"""
Close gaps in album track numbering, so a tracklist reads 1..N per disc.

Rows can leave a project without the surrounding positions moving up - the placeholder
cleanup removed [untitled] tracks and left holes, and the importer already drops video and
data tracks the same way. The API serves `position` straight to the client, so Kim Petras'
"Detour" displayed as tracks 2, 3, 4, 6, 8... - visibly broken.

    python scripts/renumber_project_tracks.py            # report only
    python scripts/renumber_project_tracks.py --execute

⚠️ This is cosmetic, and it is worth being clear about what it does NOT do. Renumbering
preserves the existing ORDER and makes the sequence contiguous; it cannot know that a track
is missing. Where a real song is absent - "Detour" is still missing Check It, Brutalist and
Basketball because our mirror snapshot predates MusicBrainz fixing them - the result is a
tidy 1..10 whose later numbers do not match the real album. That trades visibly-wrong for
invisibly-wrong, and the only true fix is re-deriving from a fresh mirror.

Positions only ever move down, but the (project_id, disc_number, position) unique constraint
is not deferrable, so each project is renumbered in two steps inside one transaction: shift
its rows out of the way, then write the final ranks.

Safe to re-run; a project already contiguous is skipped.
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

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("renumber")

OFFSET = 100000     # parks positions clear of any real value while renumbering
BATCH = 500         # projects per transaction batch

FIND_BROKEN = """
    with per_disc as (
      select project_id, disc_number, count(*) n, min(position) mn, max(position) mx
      from project_songs group by project_id, disc_number)
    select distinct project_id from per_disc where mn <> 1 or mx <> n
"""


async def find_broken() -> list[int]:
    async with async_session_factory() as db:
        return list((await db.execute(text(FIND_BROKEN))).scalars().all())


async def renumber(project_ids: list[int]) -> None:
    """Renumber each project's discs to 1..N, preserving current order."""
    async with async_session_factory() as db:
        # Park the rows first: positions only ever decrease, but the unique constraint is
        # checked per row, so compacting in place can collide with a position not yet moved.
        await db.execute(text("""
            update project_songs set position = position + :off
            where project_id = any(:ids)
        """), {"off": OFFSET, "ids": project_ids})
        # Rank within each (project, disc) by the order they were already in.
        await db.execute(text("""
            update project_songs ps set position = r.rn
            from (
              select id, row_number() over (
                       partition by project_id, disc_number order by position
                     ) rn
              from project_songs where project_id = any(:ids)
            ) r
            where ps.id = r.id
        """), {"ids": project_ids})
        await db.commit()


async def main(execute: bool) -> None:
    log.info("scanning for non-contiguous tracklists...")
    broken = await find_broken()
    log.info("%d project(s) with gapped or non-1-based numbering", len(broken))
    if not broken or not execute:
        log.info("report only - pass --execute to renumber" if broken else "nothing to do")
        return

    done = 0
    for i in range(0, len(broken), BATCH):
        chunk = broken[i:i + BATCH]
        await renumber(chunk)
        done += len(chunk)
        if done % (BATCH * 4) == 0 or done == len(broken):
            log.info("renumbered %d/%d", done, len(broken))

    left = await find_broken()
    log.info("DONE: %d project(s) renumbered, %d still non-contiguous", done, len(left))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="actually renumber (default: report)")
    asyncio.run(main(ap.parse_args().execute))
