#!/usr/bin/env python
"""
Populate `labels` from the mirror, then point `projects.label_id` at it.

Run this ONCE, after migration 0063, and **before the next `sync_from_dump.py --plan`** -
plan_run refuses to run until it is done. Change detection no longer re-derives albums when
a label changes; a rename is propagated through `projects.label_id` instead, so until that
column is populated a rename would reach nothing and be silently lost.

    python scripts/backfill_labels.py --check     # counts only, no writes
    python scripts/backfill_labels.py             # populate labels, then link projects

**Scale the app DB up first.** This rewrites ~2.8M project rows; on a db.t4g.micro that is
hours of thrashing. Bundle it with a dump refresh, when the instance is already scaled up.

Matching is by name, because the varchar is all the information we currently hold. That is
approximate: 9,943 of the mirror's 348,690 label names are shared by more than one label
(~3%). Those resolve to the lowest gid deterministically, and correct themselves the next
time the album is derived, since derivation carries the real gid. Everything here is
idempotent and resumable, so a killed run just continues.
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
from app.models.music import Label, Project  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_labels")

MIRROR_PAGE = 20_000
LINK_RANGE = 50_000     # project id RANGE per statement, never an id list


async def load_labels() -> int:
    """Copy the mirror's labels into our table, keyed on gid. Idempotent."""
    mirror_factory = mirror_session_factory()
    total, after = 0, 0
    while True:
        async with mirror_factory() as mdb:
            rows = (await mdb.execute(text(
                "SELECT id, gid::text AS gid, name FROM label "
                "WHERE id > :after ORDER BY id LIMIT :lim"
            ), {"after": after, "lim": MIRROR_PAGE})).mappings().all()
        if not rows:
            break
        after = rows[-1]["id"]

        async with async_session_factory() as db:
            async with db.begin():
                await db.execute(text("""
                    INSERT INTO labels (musicbrainz_id, name)
                    SELECT * FROM unnest(CAST(:gids AS varchar[]), CAST(:names AS varchar[]))
                    ON CONFLICT (musicbrainz_id) DO UPDATE SET name = EXCLUDED.name
                """), {"gids": [r["gid"] for r in rows], "names": [r["name"] for r in rows]})
        total += len(rows)
        log.info("labels: %d loaded (mirror id <= %d)", total, after)
    return total


async def link_projects() -> tuple[int, int]:
    """Set projects.label_id from the cached record_label, by id RANGE.

    RANGE, never an id list: scattered ids mean random lookups, measured 30x slower on this
    catalog (64s vs 2s per 10k rows). Ambiguous names resolve to the lowest gid so the result
    is deterministic across re-runs.
    """
    async with async_session_factory() as db:
        max_id = (await db.scalar(select(func.max(Project.id)))) or 0

    linked, lo, t0 = 0, 0, time.time()
    while lo <= max_id:
        hi = lo + LINK_RANGE
        async with async_session_factory() as db:
            async with db.begin():
                res = await db.execute(text("""
                    UPDATE projects p
                    SET label_id = m.label_id
                    FROM (
                        SELECT name, min(id) AS label_id FROM labels GROUP BY name
                    ) m
                    WHERE p.id >= :lo AND p.id < :hi
                      AND p.label_id IS NULL
                      AND p.record_label IS NOT NULL AND p.record_label <> ''
                      AND m.name = p.record_label
                """), {"lo": lo, "hi": hi})
                linked += res.rowcount or 0
        if lo % (LINK_RANGE * 20) == 0 or hi > max_id:
            rate = linked / max(time.time() - t0, 1)
            log.info("linked %d project(s), id < %d of %d (%.0f rows/s)", linked, hi, max_id, rate)
        lo = hi
    return linked, max_id


async def report() -> None:
    async with async_session_factory() as db:
        labels = await db.scalar(select(func.count()).select_from(Label))
        with_label = await db.scalar(
            select(func.count()).select_from(Project)
            .where(Project.record_label.isnot(None), Project.record_label != ""))
        linked = await db.scalar(
            select(func.count()).select_from(Project).where(Project.label_id.isnot(None)))
        unlinked = await db.scalar(
            select(func.count()).select_from(Project)
            .where(Project.record_label.isnot(None), Project.record_label != "",
                   Project.label_id.is_(None)))
    log.info("labels rows          : %s", f"{labels:,}")
    log.info("projects with a label: %s", f"{with_label:,}")
    log.info("  linked             : %s", f"{linked:,}")
    log.info("  still unlinked     : %s", f"{unlinked:,}")
    if unlinked:
        log.warning("plan_run will refuse to run until unlinked reaches 0 "
                    "(a name we hold no longer exists in the mirror leaves stragglers; "
                    "re-deriving those albums fixes them)")


async def main(check_only: bool) -> None:
    if check_only:
        await report()
        return
    t0 = time.time()
    n = await load_labels()
    log.info("labels loaded: %d", n)
    linked, max_id = await link_projects()
    log.info("linked %d project(s) up to id %d in %.1f min", linked, max_id, (time.time() - t0) / 60)
    await report()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="counts only, no writes")
    a = ap.parse_args()
    asyncio.run(main(a.check))
