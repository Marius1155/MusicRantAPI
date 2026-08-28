#!/usr/bin/env python
"""
Re-derive release groups whose songs imported but whose project write failed.

Derivation commits artists, then songs, then projects in three transactions (the split is
deliberate - see CLAUDE.md). A failure in the third stranded the already-committed songs on
no album; 103,426 such songs accumulated, spanning 12,528 release groups. Derivation is
idempotent, so re-deriving them creates the missing projects and their track placements.

Two sources of work, both safe to re-run:
  --from-orphans  (default) resolve orphan songs -> their release groups via the mirror.
                  Expensive: a full anti-join over `songs` plus mirror lookups (~50 min on a
                  db.t4g.micro). This is the backlog pass.
  --from-tasks    read the release groups recorded by the derive.py failure handler
                  (UnresolvedImportTask, PROJECT_WRITE_FAILED). Cheap - use this from now on.

    python scripts/recover_missing_projects.py --from-tasks --dry-run
    python scripts/recover_missing_projects.py --from-orphans --execute [--concurrency 3]

Various Artists groups cannot come back: `fetch_release_groups` carries _NOT_VARIOUS_ARTISTS
at the derivation choke point, so they are refused no matter who asks. Scale the DB up first;
the micro throttles hard once its EBS burst drains.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, text, update  # noqa: E402

from app.core.database import async_session_factory, mirror_session_factory  # noqa: E402
from app.imports.musicbrainz.derive import derive_release_groups  # noqa: E402
from app.models.tasks import ImportTaskStatus, ImportTaskType, UnresolvedImportTask  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("recover_projects")

CHUNK = 20000   # mirror lookup batch
BATCH = 25      # release groups per derive call


async def _rgs_from_tasks() -> list[str]:
    async with async_session_factory() as session:
        rows = await session.execute(
            select(UnresolvedImportTask.external_id).where(
                UnresolvedImportTask.task_type == ImportTaskType.PROJECT_WRITE_FAILED,
                UnresolvedImportTask.status != ImportTaskStatus.RESOLVED,
            )
        )
        return sorted({r[0] for r in rows.all()})


async def _rgs_from_orphans(cache: str | None = None) -> list[str]:
    """Orphan songs -> recording MBIDs -> their release groups, via the mirror.

    Cached to disk when --cache-file is given: this pass costs ~50 min (almost all of it
    mirror lookups), and paying it again for the dry run and every restart is wasteful. The
    orphan set only shrinks as we recover, so a stale cache is a superset - safe, since
    re-deriving an already-fixed group is a no-op.
    """
    if cache and os.path.exists(cache):
        with open(cache) as fh:
            rgs = json.load(fh)
        log.info("loaded %s release groups from %s", f"{len(rgs):,}", cache)
        return rgs
    t = time.time()
    async with async_session_factory() as session:
        await session.execute(text("SET statement_timeout = '3600000'"))
        gids = [r[0] for r in (await session.execute(text("""
            SELECT s.musicbrainz_id FROM songs s
             WHERE NOT EXISTS (SELECT 1 FROM project_songs ps WHERE ps.song_id = s.id)
               AND s.musicbrainz_id IS NOT NULL
        """))).all()]
    log.info("orphan songs with an MBID: %s (%.0fs)", f"{len(gids):,}", time.time() - t)

    t = time.time()
    found: set[str] = set()
    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        await mdb.execute(text("SET statement_timeout = '3600000'"))
        for i in range(0, len(gids), CHUNK):
            rows = await mdb.execute(text("""
                SELECT DISTINCT rg.gid::text
                  FROM recording rec
                  JOIN track t   ON t.recording = rec.id
                  JOIN medium m  ON m.id = t.medium
                  JOIN release rel ON rel.id = m.release AND rel.status = 1
                  JOIN release_group rg ON rg.id = rel.release_group AND rg.type IN (1,2,3)
                 WHERE rec.gid::text = ANY(:g)
            """), {"g": gids[i:i + CHUNK]})
            found.update(r[0] for r in rows.all())
            log.info("  resolved %s/%s -> %s release groups",
                     f"{min(i + CHUNK, len(gids)):,}", f"{len(gids):,}", f"{len(found):,}")
    log.info("distinct release groups behind orphans: %s (%.0fs)", f"{len(found):,}", time.time() - t)
    rgs = sorted(found)
    if cache:
        with open(cache, "w") as fh:
            json.dump(rgs, fh)
        log.info("cached to %s", cache)
    return rgs


async def _orphan_count() -> int:
    async with async_session_factory() as session:
        await session.execute(text("SET statement_timeout = '3600000'"))
        return await session.scalar(text("""
            SELECT count(*) FROM songs s
             WHERE NOT EXISTS (SELECT 1 FROM project_songs ps WHERE ps.song_id = s.id)"""))


async def _resolve_tasks(rg_mbids: list[str]) -> None:
    """Mark recorded failures resolved once their groups have been re-derived."""
    if not rg_mbids:
        return
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                update(UnresolvedImportTask)
                .where(
                    UnresolvedImportTask.task_type == ImportTaskType.PROJECT_WRITE_FAILED,
                    UnresolvedImportTask.external_id.in_(rg_mbids),
                )
                .values(status=ImportTaskStatus.RESOLVED)
            )


async def main() -> None:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--from-orphans", action="store_true", help="scan for orphan songs (slow, the backlog)")
    src.add_argument("--from-tasks", action="store_true", help="use recorded PROJECT_WRITE_FAILED rows (cheap)")
    ap.add_argument("--execute", action="store_true", help="actually re-derive (default: report only)")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--limit", type=int, help="only process the first N release groups")
    ap.add_argument("--cache-file", help="persist/reuse the orphan->release-group resolution")
    args = ap.parse_args()

    rgs = await (_rgs_from_tasks() if args.from_tasks else _rgs_from_orphans(args.cache_file))
    if args.limit:
        rgs = rgs[:args.limit]
    if not rgs:
        log.info("nothing to recover")
        return

    if not args.execute:
        log.info("DRY RUN - would re-derive %s release groups. Re-run with --execute.", f"{len(rgs):,}")
        return

    before = await _orphan_count()
    log.info("orphan songs before: %s", f"{before:,}")

    sem = asyncio.Semaphore(args.concurrency)
    done = failed = 0
    t0 = time.time()

    async def run(batch: list[str]) -> None:
        nonlocal done, failed
        async with sem:
            try:
                await derive_release_groups(batch)
                await _resolve_tasks(batch)
                done += len(batch)
            except Exception:
                failed += len(batch)
                log.exception("batch failed (%d release groups)", len(batch))
            if (done + failed) % (BATCH * 10) < BATCH:
                log.info("  %s/%s groups (%s failed, %.0fs)",
                         f"{done:,}", f"{len(rgs):,}", f"{failed:,}", time.time() - t0)

    batches = [rgs[i:i + BATCH] for i in range(0, len(rgs), BATCH)]
    await asyncio.gather(*(run(b) for b in batches))

    after = await _orphan_count()
    log.info("done: re-derived %s groups (%s failed) in %.0fs", f"{done:,}", f"{failed:,}", time.time() - t0)
    log.info("orphan songs: %s -> %s  (recovered %s)", f"{before:,}", f"{after:,}", f"{before - after:,}")
    log.info("remaining orphans are the residue: VA groups (still filtered) + groups with no valid tracks")


asyncio.run(main())
