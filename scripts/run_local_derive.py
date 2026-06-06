#!/usr/bin/env python
"""
Derive the first N release groups from the mirror into the app DB (no Celery/SQS).

    python scripts/run_local_derive.py [limit] [batch]
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.database import mirror_session_factory  # noqa: E402
from app.imports.musicbrainz import mirror_queries as mq  # noqa: E402
from app.imports.musicbrainz.derive import derive_release_groups  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("run_local_derive")


async def main(limit: int, batch: int) -> None:
    # 1) Collect the first `limit` allowed release-group MBIDs from the mirror.
    mbids: list[str] = []
    factory = mirror_session_factory()
    async with factory() as mdb:
        async for chunk in mq.iter_release_group_mbids(mdb, batch):
            mbids.extend(chunk)
            if len(mbids) >= limit:
                break
    mbids = mbids[:limit]
    log.info("Collected %d release-group MBIDs from the mirror", len(mbids))
    if not mbids:
        log.warning("No release groups found - is the mirror seeded and the schema correct?")
        return

    # 2) Derive them in batches into the app DB.
    totals = {"artists": 0, "projects": 0, "songs": 0}
    for i in range(0, len(mbids), batch):
        result = await derive_release_groups(mbids[i:i + batch])
        totals["artists"] += len(result.artist_ids)
        totals["projects"] += len(result.project_ids)
        totals["songs"] += len(result.song_ids)
        log.info("Progress %d/%d  (cumulative: %s)", min(i + batch, len(mbids)), len(mbids), totals)

    log.info("DONE - derived (gross, may include re-touches): %s", totals)


if __name__ == "__main__":
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    batch = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    asyncio.run(main(limit, batch))
