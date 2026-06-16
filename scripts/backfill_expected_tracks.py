#!/usr/bin/env python
"""
Backfill Project.expected_track_count from the MusicBrainz mirror.

The declared tracklist length (sum of the chosen release's non-video medium track
counts) - what an album *should* have - as opposed to number_of_songs, which is what
we actually imported. The client renders the gap as gray, unrateable placeholders.

Lean by design: one mirror read + one update-by-primary-key per page, no derivation
and no artist/song upserts, so it avoids the row-lock contention the full import hit.
Idempotent and resumable via a checkpoint file.

    python scripts/backfill_expected_tracks.py [--batch N] [--start-after ID]
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, update  # noqa: E402

from app.core.database import async_session_factory, mirror_session_factory  # noqa: E402
from app.imports.musicbrainz import mirror_queries as mq  # noqa: E402
from app.models.music import Project  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_expected_tracks")

_CHECKPOINT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".expected_tracks_checkpoint"
)


def _read_checkpoint() -> int:
    try:
        with open(_CHECKPOINT) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(project_id: int) -> None:
    with open(_CHECKPOINT, "w") as f:
        f.write(str(project_id))


async def _process_page(after: int, batch: int, mirror_factory) -> tuple[int, int, int] | None:
    """Backfill one keyset page. Returns (last_id, scanned, updated) or None when done."""
    async with async_session_factory() as adb:
        rows = (await adb.execute(
            select(Project.id, Project.musicbrainz_id)
            .where(Project.id > after, Project.musicbrainz_id.is_not(None))
            .order_by(Project.id)
            .limit(batch)
        )).all()
    if not rows:
        return None

    gid_to_pid = {gid: pid for pid, gid in rows}
    async with mirror_factory() as mdb:
        counts = await mq.fetch_release_expected_tracks(mdb, list(gid_to_pid))

    update_rows = [
        {"id": gid_to_pid[gid], "expected_track_count": cnt}
        for gid, cnt in counts.items()
        if gid in gid_to_pid and cnt
    ]
    if update_rows:
        async with async_session_factory() as adb:
            async with adb.begin():
                await adb.execute(update(Project), update_rows)
    return rows[-1][0], len(rows), len(update_rows)


async def _process_page_with_retry(after, batch, mirror_factory, retries: int = 5):
    """Retry a page on transient DB/connection drops; fresh sessions each attempt."""
    for attempt in range(retries):
        try:
            return await _process_page(after, batch, mirror_factory)
        except Exception as exc:
            if attempt == retries - 1:
                raise
            wait = 2 * (attempt + 1)
            log.warning("page after %d failed (%s); retry %d/%d in %ds",
                        after, exc, attempt + 1, retries, wait)
            await asyncio.sleep(wait)


async def main(batch: int, start_after: int | None) -> None:
    after = start_after if start_after is not None else _read_checkpoint()
    if after:
        log.info("Resuming after project id %d", after)

    mirror_factory = mirror_session_factory()
    scanned = 0
    updated = 0
    t0 = time.time()

    while True:
        result = await _process_page_with_retry(after, batch, mirror_factory)
        if result is None:
            break
        after, n_rows, n_updated = result
        scanned += n_rows
        updated += n_updated
        _write_checkpoint(after)
        log.info("project_id<=%d  scanned %d  set %d  ~%.0f proj/s",
                 after, scanned, updated, scanned / max(time.time() - t0, 1))

    log.info("DONE: scanned %d projects, set expected_track_count on %d, %.1f min",
             scanned, updated, (time.time() - t0) / 60)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=5000, help="projects per page")
    ap.add_argument("--start-after", type=int, default=None, help="resume after this project id")
    a = ap.parse_args()
    asyncio.run(main(a.batch, a.start_after))
