#!/usr/bin/env python
"""
Postgres -> Meilisearch backfill for the catalog, users and posts indexes.

    python scripts/backfill_meilisearch.py --check              # connectivity + doc counts + estimate
    python scripts/backfill_meilisearch.py --index users        # small indexes first
    python scripts/backfill_meilisearch.py --limit 1000000      # the sizing sample
    python scripts/backfill_meilisearch.py                      # everything

Run in-region (an EC2 in the VPC): 32M rows at laptop latency is pointless.

Keyset pagination by id, never OFFSET - at 27M songs an OFFSET scan re-reads the whole
table on every page. A checkpoint file per content type makes a killed run resumable, and
re-running is idempotent because Meilisearch upserts on the document primary key.

The Various-Artists cleanup (scripts/cleanup_va_compilations.py) has already run, so
there is no junk filter here: the 3.6M VA-only songs and 211k VA projects are gone from
Postgres. If that ever changes, fix it in Postgres rather than filtering at index time -
the index should mirror the catalog, not hide parts of it.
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

from app.core.config import settings  # noqa: E402
from app.core.database import async_session_factory  # noqa: E402
from app.models.artist import Artist  # noqa: E402
from app.models.event import Event, EventSeries  # noqa: E402
from app.models.media import MusicVideo, PerformanceVideo  # noqa: E402
from app.models.music import Project, ProjectArtist, Song, SongArtist  # noqa: E402
from app.models.social import Review  # noqa: E402
from app.models.user import User  # noqa: E402
from app.search import meili  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_meili")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CHECKPOINT_BASE = os.path.join(_REPO_ROOT, ".meili_backfill_checkpoint")

# content_type -> (model, junction, junction fk to the entity). None = the type has no
# artist credits, so its docs carry only a title.
CATALOG_TARGETS = {
    "songs": (Song, SongArtist, "song_id"),
    "projects": (Project, ProjectArtist, "project_id"),
    "artists": (Artist, None, None),
    "music_videos": (MusicVideo, None, None),
    "performance_videos": (PerformanceVideo, None, None),
    "events": (Event, None, None),
    "event_series": (EventSeries, None, None),
}


def _checkpoint_path(name: str) -> str:
    return f"{_CHECKPOINT_BASE}.{name}"


def _read_checkpoint(name: str) -> int:
    try:
        with open(_checkpoint_path(name)) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(name: str, last_id: int) -> None:
    with open(_checkpoint_path(name), "w") as f:
        f.write(str(last_id))


def _title_col(model):
    """Artists, events and series carry `name`; everything else carries `title`."""
    return model.name if hasattr(model, "name") else model.title


async def _artist_names(db, junction, fk: str, ids: list[int]) -> dict[int, list[str]]:
    """Ordered artist names per entity, batch-loaded.

    Same shape as services.catalog.builders._song_artists, but names only - the builders
    also load covers and genres, which an index document has no use for.
    """
    if junction is None or not ids:
        return {}
    col = getattr(junction, fk)
    rows = (await db.execute(
        select(col, Artist.name)
        .join(Artist, Artist.id == junction.artist_id)
        .where(col.in_(ids))
        .order_by(col, junction.position)
    )).all()
    out: dict[int, list[str]] = {}
    for entity_id, name in rows:
        out.setdefault(entity_id, []).append(name)
    return out


async def _push(index: str, docs: list[dict]) -> None:
    """Send one batch, retrying transient failures. Meilisearch queues asynchronously, so
    this returns once accepted, not once indexed."""
    for attempt in range(3):
        try:
            await meili.add_documents(index, docs)
            return
        except meili.MeiliError as exc:
            if attempt == 2:
                raise
            log.warning("batch failed (attempt %d), retrying: %s", attempt + 1, exc)
            await asyncio.sleep(1.5 * (attempt + 1))


async def backfill_catalog(content_type: str, batch: int, limit: int | None) -> int:
    """Index one catalog type, resuming from its checkpoint."""
    model, junction, fk = CATALOG_TARGETS[content_type]
    title = _title_col(model)
    after = _read_checkpoint(content_type)
    done, t0 = 0, time.time()

    while True:
        async with async_session_factory() as db:
            rows = (await db.execute(
                select(model.id, title, model.popularity_score)
                .where(model.id > after)
                .order_by(model.id)
                .limit(batch)
            )).all()
            if not rows:
                break
            ids = [r[0] for r in rows]
            names = await _artist_names(db, junction, fk, ids)

        docs = [
            meili.build_catalog_doc(
                content_type, rid, row_title, names.get(rid, ()), popularity_score=score
            )
            for rid, row_title, score in rows
        ]
        await _push(meili.CATALOG_INDEX, docs)

        after = ids[-1]
        _write_checkpoint(content_type, after)
        done += len(docs)
        if done % (batch * 20) == 0 or len(rows) < batch:
            rate = done / max(time.time() - t0, 1)
            log.info("%s: %d docs, id>%d, %.0f docs/s", content_type, done, after, rate)
        if limit and done >= limit:
            log.info("%s: hit --limit %d, stopping", content_type, limit)
            break
    return done


async def backfill_users(batch: int, limit: int | None) -> int:
    """Index active, non-deleted users only - is_indexable_user is the single definition
    of that, shared with the write-through path so the two cannot disagree."""
    after = _read_checkpoint("users")
    done = 0
    while True:
        async with async_session_factory() as db:
            users = (await db.execute(
                select(User).where(User.id > after).order_by(User.id).limit(batch)
            )).scalars().all()
        if not users:
            break
        docs = [meili.build_user_doc(u) for u in users if meili.is_indexable_user(u)]
        await _push(meili.USERS_INDEX, docs)
        after = users[-1].id
        _write_checkpoint("users", after)
        done += len(docs)
        if limit and done >= limit:
            break
    log.info("users: %d docs indexed", done)
    return done


async def backfill_posts(batch: int, limit: int | None) -> int:
    """Index live posts/reviews only. Deleted rows, tombstones and reposts are skipped by
    is_indexable_post - a deleted post reaching the index is the failure that matters here."""
    after = _read_checkpoint("posts")
    done = 0
    while True:
        async with async_session_factory() as db:
            reviews = (await db.execute(
                select(Review).where(Review.id > after).order_by(Review.id).limit(batch)
            )).scalars().all()
        if not reviews:
            break
        docs = [meili.build_post_doc(r) for r in reviews if meili.is_indexable_post(r)]
        await _push(meili.POSTS_INDEX, docs)
        after = reviews[-1].id
        _write_checkpoint("posts", after)
        done += len(docs)
        if limit and done >= limit:
            break
    log.info("posts: %d docs indexed", done)
    return done


async def preflight() -> None:
    """Check Meilisearch and Postgres, report doc counts, estimate the run."""
    if not meili.enabled():
        log.error("MEILISEARCH_URL is not set - nothing to back fill into.")
        return
    if not await meili.health():
        log.error("Meilisearch at %s is not reachable.", settings.MEILISEARCH_URL)
        return
    log.info("Meilisearch: healthy")

    total = 0
    async with async_session_factory() as db:
        for content_type, (model, _, _) in CATALOG_TARGETS.items():
            n = await db.scalar(select(func.count()).select_from(model))
            ck = _read_checkpoint(content_type)
            total += n
            log.info("%-20s %12d rows  (checkpoint id>%d)", content_type, n, ck)
        users = await db.scalar(select(func.count()).select_from(User))
        posts = await db.scalar(select(func.count()).select_from(Review))
    log.info("catalog docs: %d | users: %d | reviews: %d", total, users, posts)
    # 5k docs/s is a conservative single-writer figure; measure and revise on the box.
    log.info("estimated catalog backfill at ~5k docs/s: %.1f hours", total / 5000 / 3600)


async def main(indexes: list[str], batch: int, limit: int | None) -> None:
    if not meili.enabled():
        log.error("MEILISEARCH_URL is not set.")
        return
    t0 = time.time()

    if "catalog" in indexes:
        await meili.configure_index(meili.CATALOG_INDEX)
        for content_type in CATALOG_TARGETS:
            n = await backfill_catalog(content_type, batch, limit)
            log.info("%s: %d docs", content_type, n)
    if "users" in indexes:
        await meili.configure_index(meili.USERS_INDEX)
        await backfill_users(batch, limit)
    if "posts" in indexes:
        await meili.configure_index(meili.POSTS_INDEX)
        await backfill_posts(batch, limit)

    log.info("DONE in %.1f min", (time.time() - t0) / 60)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", choices=["catalog", "users", "posts", "all"], default="all")
    ap.add_argument("--batch", type=int, default=10000, help="rows per DB page / docs per push")
    ap.add_argument("--limit", type=int, default=None,
                    help="stop after N docs per type (the Phase 3 sizing sample)")
    ap.add_argument("--check", action="store_true", help="connectivity + counts + estimate, then exit")
    ap.add_argument("--restart", action="store_true", help="ignore checkpoints and start from the top")
    a = ap.parse_args()

    if a.restart:
        for name in [*CATALOG_TARGETS, "users", "posts"]:
            try:
                os.remove(_checkpoint_path(name))
            except FileNotFoundError:
                pass

    if a.check:
        asyncio.run(preflight())
    else:
        chosen = ["catalog", "users", "posts"] if a.index == "all" else [a.index]
        asyncio.run(main(chosen, a.batch, a.limit))
