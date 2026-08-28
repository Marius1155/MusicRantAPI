#!/usr/bin/env python
"""
Remove the Various Artists compilations already imported before the VA filter landed.

The derivation now skips release groups credited to MusicBrainz's "Various Artists"
(see imports/musicbrainz/constants.VARIOUS_ARTISTS_GID), but ~223k of them were imported
by the earlier full import. This deletes those projects and the songs that exist ONLY on
them; songs that also sit on a real release keep their row and just lose the junction.

Staging tables make it resumable: ids are staged once, then each batch deletes its rows
and removes them from staging in the same transaction, so a killed run resumes where it
stopped. Re-running after completion is a no-op.

    python scripts/cleanup_va_compilations.py                 # stage + report, no deletes
    python scripts/cleanup_va_compilations.py --execute       # stage + delete
    python scripts/cleanup_va_compilations.py --restage       # rebuild staging first

Run in-region (an EC2 in the VPC); per-batch latency dominates from a laptop.
Everything the projects/songs own goes with them via ON DELETE CASCADE; the polymorphic
tables (reviews, covers) have no FK, so they are cleaned explicitly first.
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

from app.core.database import async_session_factory  # noqa: E402
from app.imports.musicbrainz.constants import VARIOUS_ARTISTS_GID  # noqa: E402
from app.core.config import settings  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cleanup_va")

PROJ_TABLE = "_va_cleanup_projects"
SONG_TABLE = "_va_cleanup_songs"


async def _mirror_va_gids() -> list[str]:
    """Every Various-Artists release group MBID in the mirror."""
    eng = create_async_engine(
        settings.MIRROR_DATABASE_URL,
        connect_args={"server_settings": {
            "search_path": settings.MIRROR_DB_SCHEMA or "musicbrainz",
            "statement_timeout": "1800000",
        }},
    )
    try:
        async with eng.connect() as c:
            rows = await c.execute(text("""
                SELECT rg.gid::text
                  FROM release_group rg
                  JOIN artist_credit_name acn ON acn.artist_credit = rg.artist_credit
                  JOIN artist a ON a.id = acn.artist
                 WHERE rg.type IN (1,2,3) AND a.gid = CAST(:va AS uuid)
            """), {"va": VARIOUS_ARTISTS_GID})
            return [r[0] for r in rows.all()]
    finally:
        await eng.dispose()


async def stage(session, restage: bool) -> tuple[int, int]:
    """Populate the staging tables. Returns (projects, songs) still queued."""
    exists = await session.scalar(text(f"SELECT to_regclass('{PROJ_TABLE}')"))
    if exists and not restage:
        p = await session.scalar(text(f"SELECT count(*) FROM {PROJ_TABLE}"))
        s = await session.scalar(text(f"SELECT count(*) FROM {SONG_TABLE}"))
        log.info("resuming existing staging: %s projects, %s songs queued", f"{p:,}", f"{s:,}")
        return p, s

    if restage:
        await session.execute(text(f"DROP TABLE IF EXISTS {PROJ_TABLE}"))
        await session.execute(text(f"DROP TABLE IF EXISTS {SONG_TABLE}"))

    t = time.time()
    gids = await _mirror_va_gids()
    log.info("mirror: %s Various Artists release groups (%.0fs)", f"{len(gids):,}", time.time() - t)

    await session.execute(text(f"CREATE TABLE {PROJ_TABLE} (id bigint PRIMARY KEY)"))
    await session.execute(text(f"CREATE TABLE {SONG_TABLE} (id bigint PRIMARY KEY)"))
    await session.execute(text("CREATE TEMP TABLE _va_gid (gid text PRIMARY KEY)"))
    await session.execute(
        text("INSERT INTO _va_gid SELECT DISTINCT unnest(CAST(:g AS text[]))"), {"g": gids}
    )

    t = time.time()
    await session.execute(text(f"""
        INSERT INTO {PROJ_TABLE} (id)
        SELECT p.id FROM projects p JOIN _va_gid g ON g.gid = p.release_group_mbid
    """))
    await session.execute(text(f"ANALYZE {PROJ_TABLE}"))
    n_proj = await session.scalar(text(f"SELECT count(*) FROM {PROJ_TABLE}"))
    log.info("staged %s projects (%.0fs)", f"{n_proj:,}", time.time() - t)

    # Songs on a doomed project that appear on no surviving project.
    t = time.time()
    await session.execute(text(f"""
        INSERT INTO {SONG_TABLE} (id)
        SELECT ds.song_id
          FROM (SELECT DISTINCT ps.song_id
                  FROM project_songs ps JOIN {PROJ_TABLE} d ON d.id = ps.project_id) ds
         WHERE NOT EXISTS (
             SELECT 1 FROM project_songs ps2
              WHERE ps2.song_id = ds.song_id
                AND NOT EXISTS (SELECT 1 FROM {PROJ_TABLE} d2 WHERE d2.id = ps2.project_id))
    """))
    await session.execute(text(f"ANALYZE {SONG_TABLE}"))
    n_song = await session.scalar(text(f"SELECT count(*) FROM {SONG_TABLE}"))
    log.info("staged %s orphan-to-be songs (%.0fs)", f"{n_song:,}", time.time() - t)

    await session.commit()
    return n_proj, n_song


async def clean_polymorphic(session) -> None:
    """reviews + covers point at projects/songs without an FK, so cascade misses them."""
    for table, ct, staging in (
        ("reviews", "projects", PROJ_TABLE), ("reviews", "songs", SONG_TABLE),
        ("covers", "projects", PROJ_TABLE), ("covers", "songs", SONG_TABLE),
    ):
        n = (await session.execute(text(
            f"DELETE FROM {table} WHERE content_type = :ct "
            f"AND object_id IN (SELECT id FROM {staging})"
        ), {"ct": ct})).rowcount
        await session.commit()
        if n:
            log.info("deleted %s %s rows pointing at doomed %s", f"{n:,}", table, ct)


async def delete_batches(session, table: str, staging: str, batch: int) -> int:
    """Delete staged rows in batches, clearing staging in the same tx. Returns total."""
    total = 0
    t0 = time.time()
    while True:
        n = (await session.execute(text(f"""
            WITH b AS (
                DELETE FROM {staging}
                 WHERE id IN (SELECT id FROM {staging} LIMIT :n)
                RETURNING id
            )
            DELETE FROM {table} WHERE id IN (SELECT id FROM b)
        """), {"n": batch})).rowcount
        await session.commit()
        if not n:
            break
        total += n
        log.info("  %s: %s deleted (%.0fs elapsed)", table, f"{total:,}", time.time() - t0)
    return total


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="actually delete (default: report only)")
    ap.add_argument("--restage", action="store_true", help="rebuild the staging tables first")
    ap.add_argument("--batch", type=int, default=5000)
    args = ap.parse_args()

    async with async_session_factory() as session:
        await session.execute(text("SET statement_timeout = '1800000'"))
        n_proj, n_song = await stage(session, args.restage)

        if not args.execute:
            proj_tot = await session.scalar(text("SELECT count(*) FROM projects"))
            song_tot = await session.scalar(text("SELECT count(*) FROM songs"))
            log.info("DRY RUN - nothing deleted. Re-run with --execute.")
            log.info("  projects %s -> %s", f"{proj_tot:,}", f"{proj_tot - n_proj:,}")
            log.info("  songs    %s -> %s", f"{song_tot:,}", f"{song_tot - n_song:,}")
            return

        await clean_polymorphic(session)
        p = await delete_batches(session, "projects", PROJ_TABLE, args.batch)
        s = await delete_batches(session, "songs", SONG_TABLE, args.batch)
        log.info("done: deleted %s projects, %s songs", f"{p:,}", f"{s:,}")
        log.info("staging tables kept (empty); DROP %s, %s when satisfied", PROJ_TABLE, SONG_TABLE)


asyncio.run(main())
