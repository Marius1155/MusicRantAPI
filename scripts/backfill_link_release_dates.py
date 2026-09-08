#!/usr/bin/env python
"""
Backfill the release_date mirror on song_artists / project_artists (migration 0057).

The lists on an artist page rank off these columns; every existing link row has to be filled once
before the 0058 indexes are worth anything. 32M rows on song_artists, so it walks the primary key
in batches with a commit per batch rather than one transaction that would bloat the table and pin
the instance. Idempotent and resumable via a checkpoint file per table.

    python scripts/backfill_link_release_dates.py [--batch N] [--table song_artists]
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
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import settings  # noqa: E402

# Own engine rather than the app's. A long run on a small instance gets its server-side
# connection dropped, and asyncpg without a command_timeout then blocks in recv() forever -
# a silent hang the retry loop below can never see. command_timeout turns that into a
# TimeoutError the retry can act on. NullPool so a batch never picks up a stale socket.
CONNECT_TIMEOUT = 30    # seconds to establish a connection
COMMAND_TIMEOUT = 300   # per-statement ceiling; normal batches run 10-20s

engine = create_async_engine(
    settings.DATABASE_URL,
    poolclass=NullPool,
    connect_args={"timeout": CONNECT_TIMEOUT, "command_timeout": COMMAND_TIMEOUT},
)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_link_release_dates")

# link table -> (entity table, fk column)
TABLES = {
    "song_artists": ("songs", "song_id"),
    "project_artists": ("projects", "project_id"),
}

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _checkpoint_path(table: str) -> str:
    return os.path.join(_ROOT, f".link_release_backfill_{table}")


def _read_checkpoint(table: str) -> int:
    try:
        with open(_checkpoint_path(table)) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(table: str, last_id: int) -> None:
    with open(_checkpoint_path(table), "w") as f:
        f.write(str(last_id))


async def _one_batch(table: str, entity: str, fk: str, last_id: int, batch: int):
    """One batch, retried through the connection drops a long run on a small instance will hit."""
    for attempt in range(1, 6):
        try:
            return await _run_batch(table, entity, fk, last_id, batch)
        except Exception as exc:  # asyncpg drops the connection under load; resume and carry on
            if attempt == 5:
                raise
            wait = 2 ** attempt
            log.warning("%s: batch after id=%s failed (%s: %s), retrying in %ss",
                        table, last_id, type(exc).__name__, exc, wait)
            await asyncio.sleep(wait)


async def backfill(table: str, batch: int) -> None:
    entity, fk = TABLES[table]
    last_id = _read_checkpoint(table)
    log.info("%s: starting after id=%s (batch=%s, command_timeout=%ss)",
             table, last_id, batch, COMMAND_TIMEOUT)
    started = time.time()
    done = 0

    while True:
        written, edge = await _one_batch(table, entity, fk, last_id, batch)
        if edge is None:
            break
        done += written
        last_id = int(edge)
        _write_checkpoint(table, last_id)
        log.info("%s: id<=%s, %s rows written (%.0fs elapsed)", table, last_id, done, time.time() - started)

    log.info("%s: done, %s rows written in %.0fs", table, done, time.time() - started)


async def _run_batch(table: str, entity: str, fk: str, last_id: int, batch: int):
    async with async_session_factory() as session:
        # Walk the pk so each batch is a bounded range scan, and only write rows that
        # actually differ - a resumed run then costs almost nothing.
        rows = (await session.execute(
            text(
                f"WITH batch AS ("
                f"  SELECT l.id, e.release_date AS want FROM {table} l "
                f"  JOIN {entity} e ON e.id = l.{fk} "
                f"  WHERE l.id > :last_id ORDER BY l.id LIMIT :batch"
                f") "
                f"UPDATE {table} l SET release_date = b.want FROM batch b "
                f"WHERE l.id = b.id AND l.release_date IS DISTINCT FROM b.want "
                f"RETURNING l.id"
            ),
            {"last_id": last_id, "batch": batch},
        )).scalars().all()

        # RETURNING only reports rows we changed, so track progress by the batch's own range.
        edge = (await session.execute(
            text(f"SELECT max(id) FROM (SELECT id FROM {table} WHERE id > :last_id ORDER BY id LIMIT :batch) x"),
            {"last_id": last_id, "batch": batch},
        )).scalar()
        await session.commit()
        return len(rows), edge


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=50_000)
    ap.add_argument("--table", choices=sorted(TABLES), action="append")
    args = ap.parse_args()
    try:
        for table in args.table or sorted(TABLES):
            await backfill(table, args.batch)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
