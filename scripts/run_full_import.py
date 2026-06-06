#!/usr/bin/env python
"""
Full mirror -> app DB import. Run in-region (latency per batch dominates otherwise).

Derives every release group from the mirror in id order, with bounded concurrency
and a resumable checkpoint. Idempotent, so resuming/re-running is safe.

    python scripts/run_full_import.py --check     # connectivity + size + time estimate
    python scripts/run_full_import.py [--concurrency N] [--batch N] [--start-after ID] [--end-at ID]
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select  # noqa: E402

from app.core.database import async_session_factory, mirror_session_factory  # noqa: E402
from app.imports.musicbrainz import mirror_queries as mq  # noqa: E402
from app.imports.musicbrainz.derive import derive_release_groups  # noqa: E402
from app.models.music import Project  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("run_full_import")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CHECKPOINT_BASE = os.path.join(_REPO_ROOT, ".full_import_checkpoint")


def _checkpoint_path(shards: int, shard: int) -> str:
    return _CHECKPOINT_BASE if shards <= 1 else f"{_CHECKPOINT_BASE}.{shard}"


def _read_checkpoint(path: str) -> int:
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(path: str, rg_id: int) -> None:
    with open(path, "w") as f:
        f.write(str(rg_id))


async def _derive_with_retry(mbids: list[str], retries: int = 3) -> dict:
    """Derive one chunk, retrying transient failures (e.g. upsert deadlocks)."""
    for attempt in range(retries):
        try:
            r = await derive_release_groups(mbids)
            return {"artists": len(r.artist_ids), "projects": len(r.project_ids), "songs": len(r.song_ids)}
        except Exception as exc:  # one bad chunk shouldn't kill the run
            if attempt == retries - 1:
                log.error("Chunk of %d rgs failed after %d attempts: %s", len(mbids), retries, exc)
                return {"artists": 0, "projects": 0, "songs": 0, "failed": len(mbids)}
            await asyncio.sleep(1.5 * (attempt + 1))
    return {"artists": 0, "projects": 0, "songs": 0}


async def preflight(concurrency: int, batch: int) -> None:
    """Check both DB connections, report sizes, and estimate the full run time."""
    factory = mirror_session_factory()
    async with factory() as mdb:
        total = await mq.count_release_groups(mdb)
        sample = [r["gid"] for r in await mq.fetch_rg_id_page(mdb, 0, 30)]
    log.info("mirror OK: %d release groups to import", total)

    async with async_session_factory() as adb:
        projects = await adb.scalar(select(func.count()).select_from(Project))
    log.info("app DB OK: %d projects currently derived", projects)

    t0 = time.time()
    await derive_release_groups(sample)
    rate = len(sample) / max(time.time() - t0, 0.001)
    eta_h = total / rate / 3600 if rate else 0
    log.info("probe: %.1f rg/s on one process; ~%.1f h at this rate "
             "(divide by --concurrency %d for a rough full-run estimate)",
             rate, eta_h, concurrency)


async def main(concurrency: int, batch: int, start_after: int | None, end_at: int | None,
               shards: int, shard: int) -> None:
    checkpoint = _checkpoint_path(shards, shard)
    after = start_after if start_after is not None else _read_checkpoint(checkpoint)
    tag = f"[shard {shard}/{shards}] " if shards > 1 else ""
    if after:
        log.info("%sStarting after release_group id %d", tag, after)

    page = concurrency * batch  # each page is run as `concurrency` parallel chunks
    totals = {"artists": 0, "projects": 0, "songs": 0, "failed": 0}
    done = 0
    t0 = time.time()
    factory = mirror_session_factory()

    while True:
        async with factory() as mdb:
            rows = await mq.fetch_rg_id_page(mdb, after, page, shards, shard)
        if not rows:
            break

        mbids = [r["gid"] for r in rows]
        chunks = [mbids[i:i + batch] for i in range(0, len(mbids), batch)]
        for r in await asyncio.gather(*[_derive_with_retry(c) for c in chunks]):
            for k in totals:
                totals[k] += r.get(k, 0)

        after = rows[-1]["id"]
        done += len(rows)
        _write_checkpoint(checkpoint, after)
        elapsed = time.time() - t0
        log.info(
            "%srg_id<=%d  +%d (run total %d)  totals=%s  ~%.1f rg/s",
            tag, after, len(rows), done, totals, done / max(elapsed, 1),
        )
        if end_at and after >= end_at:
            break

    log.info("%sDONE: %d release groups this run, totals=%s, %.1f min",
             tag, done, totals, (time.time() - t0) / 60)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=4, help="parallel derive chunks per page")
    ap.add_argument("--batch", type=int, default=100, help="release groups per chunk")
    ap.add_argument("--start-after", type=int, default=None, help="resume after this rg id (default: checkpoint file)")
    ap.add_argument("--end-at", type=int, default=None, help="stop once past this rg id (for partitioning)")
    ap.add_argument("--shards", type=int, default=1, help="total parallel processes")
    ap.add_argument("--shard", type=int, default=0, help="this process's index, 0..shards-1")
    ap.add_argument("--check", action="store_true", help="connectivity + size + time estimate, then exit")
    a = ap.parse_args()
    if a.check:
        asyncio.run(preflight(a.concurrency, a.batch))
    else:
        asyncio.run(main(a.concurrency, a.batch, a.start_after, a.end_at, a.shards, a.shard))
