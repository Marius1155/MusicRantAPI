#!/usr/bin/env python
"""
Recompute Artist.catalog_size = distinct reviewable entities (projects + songs) credited
to each artist. The denominator in the discovery affinity formula (review_count/catalog).

Run after a full catalog import or a dump sync (same precedent as
scripts/backfill_expected_tracks.py). One set-based UPDATE: a single pass over
project_artists + song_artists grouped by artist, so it doesn't need an artist_id index.

    python scripts/backfill_catalog_size.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.database import async_session_factory  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_catalog_size")

_RECOMPUTE = text(
    """
    UPDATE artists a SET catalog_size = COALESCE(sub.cnt, 0) FROM (
        SELECT artist_id, COUNT(*) AS cnt FROM (
            SELECT artist_id FROM project_artists
            UNION ALL
            SELECT artist_id FROM song_artists
        ) x GROUP BY artist_id
    ) sub WHERE a.id = sub.artist_id AND a.catalog_size IS DISTINCT FROM sub.cnt
    """
)


async def main() -> None:
    t0 = time.time()
    async with async_session_factory() as db:
        async with db.begin():
            result = await db.execute(_RECOMPUTE)
        log.info("updated catalog_size on %d artists in %.1fs", result.rowcount, time.time() - t0)


if __name__ == "__main__":
    asyncio.run(main())
