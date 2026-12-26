#!/usr/bin/env python
"""
Push the search backlog a bulk catalog refresh left behind, then drop it.

A refresh drained with SEARCH_INDEX_BACKLOG=1 and the search box off records the ids of every
artist, album and song it really changed in `search_reindex_backlog` (see
app.search.indexing). Run this with MEILISEARCH_URL set once the box is up:

    python scripts/reindex_backlog.py            # push everything, drop the table when empty
    python scripts/reindex_backlog.py --status   # counts per content type only

Rows are deleted as their chunk is accepted, so it can be stopped and re-run at any point.
Uses sync_catalog, which also removes documents whose row no longer exists.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("reindex_backlog")

CHUNK = 1000


async def main(status_only: bool) -> None:
    from sqlalchemy import text

    from app.core.database import async_session_factory
    from app.search import indexing, meili

    table = indexing.BACKLOG_TABLE
    async with async_session_factory() as db:
        exists = await db.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table})
        if not exists:
            log.info("no backlog table - nothing to push")
            return
        counts = (await db.execute(
            text(f"SELECT content_type, count(*) FROM {table} GROUP BY 1 ORDER BY 1")
        )).all()
    for ct, n in counts:
        log.info("backlog %s: %d", ct, n)
    if status_only:
        return
    if not meili.enabled():
        sys.exit("MEILISEARCH_URL is not set - start the search box and set it first")

    for ct, total in counts:
        done = 0
        while True:
            async with async_session_factory() as db:
                ids = list((await db.execute(
                    text(f"SELECT object_id FROM {table} WHERE content_type = :ct "
                         f"ORDER BY object_id LIMIT {CHUNK}"), {"ct": ct}
                )).scalars())
                if not ids:
                    break
                # Not best_effort: a failure here must stop the run, not drop the ids.
                await indexing.sync_catalog(db, ct, ids)
                await db.execute(
                    text(f"DELETE FROM {table} WHERE content_type = :ct "
                         "AND object_id = ANY(CAST(:ids AS bigint[]))"), {"ct": ct, "ids": ids}
                )
                await db.commit()
            done += len(ids)
            if done % (CHUNK * 20) == 0 or done >= total:
                log.info("%s: %d / %d", ct, done, total)

    async with async_session_factory() as db:
        left = await db.scalar(text(f"SELECT count(*) FROM {table}"))
        if left == 0:
            await db.execute(text(f"DROP TABLE {table}"))
            await db.commit()
            log.info("backlog pushed; table dropped")
        else:
            log.warning("%d rows still in the backlog (written while this ran?) - re-run", left)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true", help="show counts only")
    a = ap.parse_args()
    asyncio.run(main(a.status))
