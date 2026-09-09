#!/usr/bin/env python
"""
Backfill projects.secondary_types (migration 0070) from the MusicBrainz mirror.

Every project already stores its release_group_mbid, so this walks our projects in primary-key
batches, asks the mirror for the secondary types of that batch's release groups, and writes
back only the rows that actually differ. New imports get this from derive.py; this is only for
the ~3.7M rows that predate the column.

Idempotent and resumable via a checkpoint file, like the other backfills. A re-run after an
interruption costs almost nothing because unchanged rows are skipped.

    python scripts/backfill_secondary_types.py [--batch N]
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

from sqlalchemy import bindparam, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import mirror_session_factory  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_secondary_types")

# Own engine with a statement ceiling: a dropped connection on a long run must raise rather
# than hang forever in recv(). See scripts/backfill_link_release_dates.py.
COMMAND_TIMEOUT = 300

engine = create_async_engine(
    settings.DATABASE_URL,
    poolclass=NullPool,
    connect_args={"timeout": 30, "command_timeout": COMMAND_TIMEOUT},
)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CHECKPOINT = os.path.join(_ROOT, ".secondary_types_backfill")


def _read_checkpoint() -> int:
    try:
        with open(_CHECKPOINT) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(last_id: int) -> None:
    with open(_CHECKPOINT, "w") as f:
        f.write(str(last_id))


async def _mirror_types(rg_mbids: list[str]) -> dict[str, list[str]]:
    """release_group gid -> its secondary type names."""
    if not rg_mbids:
        return {}
    out: dict[str, list[str]] = defaultdict(list)
    async with mirror_session_factory()() as mdb:
        rows = (await mdb.execute(
            text("""
                SELECT rg.gid::text AS gid, st.name
                FROM release_group rg
                JOIN release_group_secondary_type_join j ON j.release_group = rg.id
                JOIN release_group_secondary_type st ON st.id = j.secondary_type
                WHERE rg.gid::text IN :gids
            """).bindparams(bindparam("gids", expanding=True)),
            {"gids": rg_mbids},
        )).all()
    for gid, name in rows:
        out[gid].append(name)
    # MB can carry the same secondary type twice on one release group; dedupe so the
    # stored array is a clean set and re-runs compare equal.
    return {gid: sorted(set(names)) for gid, names in out.items()}


async def _one_batch(last_id: int, batch: int) -> tuple[int, int | None]:
    """Returns (rows written, highest project id seen). None id = done."""
    async with async_session_factory() as session:
        rows = (await session.execute(
            text("""
                SELECT id, release_group_mbid, secondary_types
                FROM projects
                WHERE id > :last_id
                ORDER BY id
                LIMIT :batch
            """),
            {"last_id": last_id, "batch": batch},
        )).all()
        if not rows:
            return 0, None

        edge = rows[-1][0]
        gids = [gid for _, gid, _ in rows if gid]
        by_gid = await _mirror_types(gids)

        # Only write rows whose value actually changes, so a resumed run is nearly free.
        updates = [
            {"pid": pid, "types": by_gid.get(gid, [])}
            for pid, gid, current in rows
            if sorted(current or []) != by_gid.get(gid, [])
        ]
        if updates:
            await session.execute(
                text("UPDATE projects SET secondary_types = :types WHERE id = :pid"),
                updates,
            )
            await session.commit()
        return len(updates), edge


async def backfill(batch: int) -> None:
    last_id = _read_checkpoint()
    log.info("starting after id=%s (batch=%s)", last_id, batch)
    started, done = time.time(), 0
    while True:
        written, edge = await _one_batch(last_id, batch)
        if edge is None:
            break
        done += written
        last_id = edge
        _write_checkpoint(last_id)
        log.info("id<=%s, %s rows written (%.0fs elapsed)", last_id, done, time.time() - started)
    log.info("done, %s rows written in %.0fs", done, time.time() - started)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=5_000)
    args = ap.parse_args()
    try:
        await backfill(args.batch)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
