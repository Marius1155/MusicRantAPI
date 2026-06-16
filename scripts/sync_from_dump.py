#!/usr/bin/env python
"""
Incremental sync after loading a fresh MusicBrainz dump into the mirror.

Detects the release groups / artists whose mirror rows changed since the last sync
(`last_updated` high-water-mark in import_state) and re-derives only those into the app DB -
never the full catalog. Renamed artists also get their albums'/songs' search_text refreshed.
Idempotent (everything upserts), so stopping/rerunning is safe.

Run in-region after the mirror reload, then advance the high-water-mark on success.

    python scripts/sync_from_dump.py --dry-run            # detect + count only, no writes
    python scripts/sync_from_dump.py [--since YYYY-MM-DD] [--concurrency N] [--batch N]

First run only: import_state has no high-water-mark yet, so pass --since with the date of the
dump the initial full import was built from (e.g. --since 2026-06-06).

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
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.database import async_session_factory  # noqa: E402
from app.imports.musicbrainz.derive import derive_artists, derive_release_groups  # noqa: E402
from app.imports.musicbrainz.importers import ensure_import_state  # noqa: E402
from app.imports.musicbrainz.incremental import (  # noqa: E402
    collect_changes,
    get_artist_names,
    refresh_artist_search_text,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sync_from_dump")


def _parse_since(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def _resolve_since(override: str | None) -> datetime:
    if override:
        return _parse_since(override)
    async with async_session_factory() as session:
        state = await ensure_import_state(session)
        if state.last_dump_sync_at is None:
            sys.exit("No stored high-water-mark yet. First run: pass --since <initial dump date>.")
        return state.last_dump_sync_at


async def _derive_with_retry(mbids: list[str], retries: int = 3) -> None:
    for attempt in range(retries):
        try:
            await derive_release_groups(mbids)
            return
        except Exception as exc:  # one bad chunk shouldn't kill the run
            if attempt == retries - 1:
                log.error("Chunk of %d rgs failed after %d attempts: %s", len(mbids), retries, exc)
                return
            await asyncio.sleep(1.5 * (attempt + 1))


async def _derive_release_groups(rg_mbids: list[str], concurrency: int, batch: int) -> None:
    chunks = [rg_mbids[i:i + batch] for i in range(0, len(rg_mbids), batch)]
    sem = asyncio.Semaphore(concurrency)

    async def run(chunk: list[str]) -> None:
        async with sem:
            await _derive_with_retry(chunk)

    done = 0
    t0 = time.time()
    for wave in [chunks[i:i + concurrency] for i in range(0, len(chunks), concurrency)]:
        await asyncio.gather(*[run(c) for c in wave])
        done += sum(len(c) for c in wave)
        log.info("release groups: %d/%d  ~%.1f rg/s", done, len(rg_mbids), done / max(time.time() - t0, 1))


async def _sync_artists(artist_mbids: list[str], concurrency: int, batch: int) -> None:
    """Re-derive changed artists, then refresh search_text for any whose name actually changed."""
    before = await get_artist_names(artist_mbids)

    chunks = [artist_mbids[i:i + batch] for i in range(0, len(artist_mbids), batch)]
    sem = asyncio.Semaphore(concurrency)

    async def run(chunk: list[str]) -> None:
        async with sem:
            await derive_artists(chunk)

    for wave in [chunks[i:i + concurrency] for i in range(0, len(chunks), concurrency)]:
        await asyncio.gather(*[run(c) for c in wave])

    after = await get_artist_names(artist_mbids)
    renamed = [gid for gid in artist_mbids if gid in before and before[gid] != after.get(gid)]
    log.info("artists: %d re-derived, %d renamed", len(artist_mbids), len(renamed))
    if renamed:
        projects, songs = await refresh_artist_search_text(renamed)
        log.info("renamed-artist search_text refresh: %d projects, %d songs", projects, songs)


async def main(since_arg: str | None, concurrency: int, batch: int, dry_run: bool) -> None:
    since = await _resolve_since(since_arg)
    log.info("Detecting changes since %s", since.isoformat())

    changes = await collect_changes(since)
    log.info("changed: %d release groups, %d artists (new high-water-mark: %s)",
             len(changes.rg_mbids), len(changes.artist_mbids), changes.new_high_water)

    if dry_run:
        log.info("dry run - no writes")
        return

    if changes.rg_mbids:
        await _derive_release_groups(sorted(changes.rg_mbids), concurrency, batch)
    if changes.artist_mbids:
        await _sync_artists(sorted(changes.artist_mbids), concurrency, batch)

    if changes.new_high_water is not None:
        async with async_session_factory() as session:
            async with session.begin():
                state = await ensure_import_state(session)
                state.last_dump_sync_at = changes.new_high_water
        log.info("advanced high-water-mark to %s", changes.new_high_water.isoformat())

    log.info("DONE")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None, help="override start (ISO date/datetime); default: stored high-water-mark")
    ap.add_argument("--concurrency", type=int, default=3, help="parallel derive chunks")
    ap.add_argument("--batch", type=int, default=8, help="release groups / artists per chunk")
    ap.add_argument("--dry-run", action="store_true", help="detect + count only, no writes")
    a = ap.parse_args()
    asyncio.run(main(a.since, a.concurrency, a.batch, a.dry_run))
