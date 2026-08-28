#!/usr/bin/env python
"""
Drop / rebuild the two GIN search indexes on `songs` around a bulk write.

GIN maintenance dominates large deletes and inserts: the trgm index alone is ~1.8GB, and
paying for it per row makes a multi-million-row pass an order of magnitude slower. The full
import already does this (drop before the load, rebuild after); mass deletes want the same.
Song search is degraded while they are gone - the FTS query still runs, it just seq-scans.

    python scripts/song_search_indexes.py --status
    python scripts/song_search_indexes.py --drop        # before the bulk pass
    python scripts/song_search_indexes.py --rebuild     # after

The rebuild is CONCURRENTLY, so it never blocks reads or writes; it is slower than a plain
build but safe to run against a live API. Both operations are idempotent.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.core.config import settings  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("song_search_indexes")

# Must match app/models/mixins.py SearchableMixin (verified against pg_indexes).
INDEXES = [
    ("ix_songs_search_vec", "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_songs_search_vec "
                            "ON public.songs USING gin (search_vector)"),
    ("ix_songs_search_trgm", "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_songs_search_trgm "
                             "ON public.songs USING gin (immutable_unaccent(search_text) gin_trgm_ops)"),
]


def _engine():
    return create_async_engine(
        settings.DATABASE_URL,
        isolation_level="AUTOCOMMIT",  # CONCURRENTLY cannot run inside a transaction
        connect_args={"server_settings": {"statement_timeout": "0"}},
    )


async def status(c) -> None:
    rows = (await c.execute(text("""
        SELECT i.indexname, pg_size_pretty(pg_relation_size(i.indexname::regclass)) AS sz,
               ix.indisvalid
          FROM pg_indexes i
          JOIN pg_class ci ON ci.relname = i.indexname
          JOIN pg_index ix ON ix.indexrelid = ci.oid
         WHERE i.tablename = 'songs' AND i.schemaname = 'public'
           AND i.indexname IN ('ix_songs_search_vec','ix_songs_search_trgm')
    """))).all()
    if not rows:
        log.info("both GIN indexes are ABSENT (song search is seq-scanning)")
    for r in rows:
        log.info("%s  %s  valid=%s", r.indexname, r.sz, r.indisvalid)
    n = (await c.execute(text("SELECT count(*) FROM songs"))).scalar()
    log.info("songs: %s rows", f"{n:,}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--drop", action="store_true")
    g.add_argument("--rebuild", action="store_true")
    g.add_argument("--status", action="store_true")
    args = ap.parse_args()

    eng = _engine()
    try:
        async with eng.connect() as c:
            if args.status:
                await status(c)
                return
            if args.drop:
                for name, _ in INDEXES:
                    t = time.time()
                    await c.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
                    log.info("dropped %s (%.0fs)", name, time.time() - t)
                log.info("song search is now degraded until --rebuild")
            else:
                # A bigger maintenance_work_mem is the single biggest lever on GIN build time.
                await c.execute(text("SET maintenance_work_mem = '2GB'"))
                for name, ddl in INDEXES:
                    t = time.time()
                    await c.execute(text(ddl))
                    log.info("rebuilt %s (%.0fs)", name, time.time() - t)
                await c.execute(text("ANALYZE songs"))
                log.info("song search restored")
    finally:
        await eng.dispose()


asyncio.run(main())
