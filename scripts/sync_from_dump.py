#!/usr/bin/env python
"""
Incremental sync after loading a fresh MusicBrainz dump into the mirror.

Detects the release groups / artists whose mirror rows changed since the last sync
(`last_updated` high-water-mark in import_state), writes them to a durable ledger, and lets
the workers apply it. Only what changed is re-derived, never the full catalog, and everything
upserts, so stopping and re-running is safe.

    python scripts/sync_from_dump.py --plan      # after the mirror reload: guards + ledger
    python scripts/sync_from_dump.py --status    # recent runs and what is left
    python scripts/sync_from_dump.py --drain     # apply it here instead of waiting for Beat

Planning refuses to run against a mirror that is empty, shrunken, or simply not reloaded -
Stage A is a truncate-and-reload, and deriving from a half-loaded mirror would read missing
rows as deletions.

Beat drains the ledger every 5 minutes on its own; --drain does the same work from this
machine, which is much faster from the in-region EC2 right after a reload. Both take the same
advisory lock, so they can never apply overlapping slices.

The high-water-mark advances only once every item is settled. Items that failed are carried
into the next run's plan rather than skipped - the previous version logged a failed chunk and
advanced anyway, so those changes were lost with no record they had existed.

First run only: import_state has no high-water-mark yet, so seed
`ImportState.last_dump_sync_at` with the date of the dump the initial full import was built
from (e.g. 2026-06-06).

One-time mirror prep (makes detection near-instant; the mirror is reconstructible, so extra
indexes are free): create btree indexes on last_updated -
    CREATE INDEX ON release_group(last_updated); CREATE INDEX ON release(last_updated);
    CREATE INDEX ON recording(last_updated);     CREATE INDEX ON track(last_updated);
    CREATE INDEX ON medium(last_updated);        CREATE INDEX ON artist(last_updated);
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sync_from_dump")


async def cmd_plan() -> None:
    """Detect what changed and write it to the ledger. Run this after the mirror reload."""
    from app.services.dump_sync import SyncNotReady, plan_run

    try:
        r = await plan_run()
    except SyncNotReady as exc:
        sys.exit(f"not planning: {exc}")
    log.info("run %d planned: %d release groups, %d artists, %d labels (%d carried forward "
             "from earlier failures)", r.run_id, r.rg_count, r.artist_count, r.label_count,
             r.carried_forward)
    log.info("candidate high-water-mark: %s", r.candidate_high_water)
    log.info("Beat drains this automatically every 5 minutes; --drain runs it here instead.")


async def cmd_drain(ticks: int | None) -> None:
    """Drain the open run from this machine - the same slice the Beat task applies, in a loop.

    Useful from the in-region EC2 right after a reload, where the work goes far faster than
    a 5-minute cadence. Safe to run alongside Beat: both take the advisory lock, so only one
    is ever applying a slice.
    """
    from app.core.database import async_session_factory
    from app.services import dump_sync
    from app.workers.import_tasks import _drain_sync_ledger

    tick = 0
    while ticks is None or tick < ticks:
        async with async_session_factory() as db:
            run_id = await dump_sync.open_run_id(db)
            if run_id is None:
                log.info("no open run - nothing to drain")
                return
            pending, in_progress, failed = await dump_sync.remaining(db, run_id)
        if not pending and not in_progress:
            log.info("run %d drained (%d failed, carried to the next run)", run_id, failed)
            await _drain_sync_ledger()   # lets it finalize + reconcile the index
            return
        log.info("run %d: %d pending, %d in progress, %d failed", run_id, pending, in_progress, failed)
        await _drain_sync_ledger()
        tick += 1


async def cmd_status() -> None:
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.models.tasks import SyncRun
    from app.services import dump_sync

    async with async_session_factory() as db:
        runs = (await db.execute(
            select(SyncRun).order_by(SyncRun.planned_at.desc()).limit(5)
        )).scalars().all()
        for r in runs:
            line = (f"run {r.id} [{r.status.value}] planned {r.planned_at:%Y-%m-%d %H:%M} "
                    f"rgs={r.rg_count} artists={r.artist_count}")
            if r.status.value == "DRAINING":
                p, ip, f = await dump_sync.remaining(db, r.id)
                line += f"  pending={p} in_progress={ip} failed={f}"
            if r.notes:
                line += f"  ({r.notes})"
            log.info(line)
        if not runs:
            log.info("no sync runs yet")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_mutually_exclusive_group(required=True)
    sub.add_argument("--plan", action="store_true",
                     help="detect changes and write the ledger (run after a mirror reload)")
    sub.add_argument("--drain", action="store_true",
                     help="apply the open run from this machine instead of waiting for Beat")
    sub.add_argument("--status", action="store_true", help="show recent runs")
    ap.add_argument("--ticks", type=int, default=None,
                    help="with --drain: stop after N slices (default: until drained)")
    a = ap.parse_args()

    if a.plan:
        asyncio.run(cmd_plan())
    elif a.drain:
        asyncio.run(cmd_drain(a.ticks))
    else:
        asyncio.run(cmd_status())
