#!/usr/bin/env python
"""
Upload covers + store colors for the first N already-derived projects.
Safe to re-run (stable Cloudinary id, idempotent cover row).

    python scripts/run_local_covers.py [limit]
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import async_session_factory  # noqa: E402
from app.imports.musicbrainz.covers import CoverUploadError, upload_release_group_cover  # noqa: E402
from app.imports.musicbrainz.importers import upsert_cover  # noqa: E402
from app.models.music import Project  # noqa: E402
from app.utils.colors import process_album_colors  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("run_local_covers")

_BG_FIELDS = ("primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark")


def _format_colors(colors: dict[str, str]) -> str:
    """One line per background: bg | text | star."""
    return "\n".join(
        f"      {f:<22} bg={colors[f]}  text={colors[f + '_text']}  star={colors[f + '_star']}"
        for f in _BG_FIELDS
    )


async def main(limit: int) -> None:
    if not settings.CLOUDINARY_CLOUD_NAME:
        log.error("CLOUDINARY_CLOUD_NAME is empty - set the three CLOUDINARY_* vars in .env first.")
        return

    async with async_session_factory() as db:
        rows = await db.execute(
            select(Project.id, Project.title, Project.release_group_mbid)
            .where(Project.release_group_mbid.isnot(None))
            .order_by(Project.id)
            .limit(limit)
        )
        projects = rows.all()

    log.info("Testing covers for %d projects", len(projects))

    uploaded = no_cover = errored = 0
    for pid, title, rg_mbid in projects:
        try:
            result = await upload_release_group_cover(rg_mbid)
        except CoverUploadError as exc:
            errored += 1
            log.warning("  [transient error] #%s %s: %s", pid, title, exc)
            continue
        if result is None:
            no_cover += 1
            log.info("  [no cover/CAA miss] #%s %s", pid, title)
            continue

        cloudinary_url, raw_colors = result
        colors = process_album_colors(raw_colors)

        async with async_session_factory() as db:
            async with db.begin():
                cover_id = await upsert_cover(db, pid, cloudinary_url, colors)

        uploaded += 1
        log.info(
            "  [ok] #%s %s  url=%s  (cover_id=%s)\n%s",
            pid, title, cloudinary_url, cover_id, _format_colors(colors),
        )

    log.info("DONE - uploaded=%d  no_cover=%d  errored=%d", uploaded, no_cover, errored)


if __name__ == "__main__":
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    asyncio.run(main(limit))
