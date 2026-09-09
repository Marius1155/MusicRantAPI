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

from sqlalchemy import func, null, select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import async_session_factory  # noqa: E402
from app.models.artist import Artist  # noqa: E402
from app.models.social import Review  # noqa: E402
from app.models.user import User  # noqa: E402
from app.search import indexing, meili  # noqa: E402
from app.search.indexing import CATALOG_TARGETS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_meili")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CHECKPOINT_BASE = os.path.join(_REPO_ROOT, ".meili_backfill_checkpoint")

def _checkpoint_path(name: str, shard: int = 0, shards: int = 1) -> str:
    """One checkpoint per (type, shard) so parallel processes never clobber each other."""
    base = f"{_CHECKPOINT_BASE}.{name}"
    return base if shards <= 1 else f"{base}.{shard}"


def _read_checkpoint(name: str, shard: int = 0, shards: int = 1) -> int:
    try:
        with open(_checkpoint_path(name, shard, shards)) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _write_checkpoint(name: str, last_id: int, shard: int = 0, shards: int = 1) -> None:
    with open(_checkpoint_path(name, shard, shards), "w") as f:
        f.write(str(last_id))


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


async def _max_id(db, model) -> int:
    return (await db.execute(select(func.max(model.id)))).scalar() or 0


async def backfill_catalog(content_type: str, batch: int, limit: int | None,
                           shard: int = 0, shards: int = 1,
                           only_with_work: bool = False) -> int:
    """Index one catalog type by walking the id space in ranges.

    Ranges, not "fetch N rows then look their artists up". Measured on prod: paging 10k rows
    and then loading their artist credits by id list took **64s per batch** (157 docs/s,
    ~48h for songs) because 10k scattered ids mean 10k random lookups into a 32M-row
    junction table and then into artists - on a db.t4g.micro with 1GB of cache, almost every
    one is a cold read. One LEFT JOIN over a contiguous id range instead runs at ~5000
    songs/s, a ~30x difference, because everything is a sequential scan of id-ordered pages
    (EXPLAIN shows shared hit only, no reads).

    Sharding splits the id space into contiguous slices for the same reason: `id % shards`
    is not sargable, so every shard re-reads the whole range and four of them were ~11x
    slower each, not 4x faster together.
    """
    model, junction, fk = CATALOG_TARGETS[content_type]
    title = indexing.title_column(model)
    tag = f"[{shard}/{shards}] " if shards > 1 else ""
    # Songs without a work keep the old title+artist dedup_key, so after the work backfill
    # only the ones that got a work actually changed - roughly a fifth of the table. The
    # id-range scan still reads the same pages, but a fifth of the documents are pushed,
    # and pushing is what Meilisearch spends its time on.
    work_only = only_with_work and getattr(model, "work_mbid", None) is not None

    async with async_session_factory() as db:
        top = await _max_id(db, model)
    if top == 0:
        return 0

    # Contiguous slice of the id space for this shard.
    span = top // shards + 1
    lo, hi_bound = shard * span, min((shard + 1) * span, top)
    after = max(_read_checkpoint(content_type, shard, shards), lo)

    done, t0 = 0, time.time()
    while after < hi_bound:
        hi = min(after + batch, hi_bound)
        async with async_session_factory() as db:
            # Only songs have a work; it is part of their dedup_key, so a rebuild that
            # omitted it would quietly drop every song back to the title+artist key and
            # undo the work backfill.
            work = getattr(model, "work_mbid", null().label("work_mbid"))
            stmt = (
                select(model.id, title, model.popularity_score, work, Artist.name)
                .select_from(model)
                .outerjoin(junction, getattr(junction, fk) == model.id)
                .outerjoin(Artist, Artist.id == junction.artist_id)
                .where(model.id > after, model.id <= hi)
                .order_by(model.id, junction.position)
            ) if junction is not None else (
                select(model.id, title, model.popularity_score, work,
                       null().label('name'))
                .where(model.id > after, model.id <= hi)
                .order_by(model.id)
            )
            if work_only:
                stmt = stmt.where(model.work_mbid.isnot(None))
            rows = (await db.execute(stmt)).all()

        # The join fans out one row per artist credit; fold back to one doc per entity.
        grouped: dict[int, tuple[str, float, str | None, list[str]]] = {}
        for rid, row_title, score, work_mbid, artist in rows:
            entry = grouped.setdefault(rid, (row_title, score, work_mbid, []))
            if artist:
                entry[3].append(artist)
        docs = [
            meili.build_catalog_doc(content_type, rid, t, names,
                                    popularity_score=sc, work_mbid=wk)
            for rid, (t, sc, wk, names) in grouped.items()
        ]
        await _push(meili.CATALOG_INDEX, docs)

        after = hi
        _write_checkpoint(content_type, after, shard, shards)
        done += len(docs)
        if done and (done // max(batch, 1)) % 20 == 0 or after >= hi_bound:
            rate = done / max(time.time() - t0, 1)
            log.info("%s%s: %d docs, id<=%d/%d, %.0f docs/s",
                     tag, content_type, done, after, hi_bound, rate)
        if limit and done >= limit:
            log.info("%s%s: hit --limit %d, stopping", tag, content_type, limit)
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


async def main(indexes: list[str], batch: int, limit: int | None,
               shard: int = 0, shards: int = 1,
               content_types: list[str] | None = None,
               only_with_work: bool = False) -> None:
    if not meili.enabled():
        log.error("MEILISEARCH_URL is not set.")
        return
    t0 = time.time()

    if "catalog" in indexes:
        # Only one process should write index settings; the others would race on it.
        if shard == 0:
            await meili.configure_index(meili.CATALOG_INDEX)
        for content_type in (content_types or CATALOG_TARGETS):
            n = await backfill_catalog(content_type, batch, limit, shard, shards,
                                       only_with_work)
            log.info("%s: %d docs", content_type, n)
    # users and posts are small and not sharded, so only one process does them; the others
    # would just redo identical work.
    if "users" in indexes and shard == 0:
        await meili.configure_index(meili.USERS_INDEX)
        await backfill_users(batch, limit)
    if "posts" in indexes and shard == 0:
        await meili.configure_index(meili.POSTS_INDEX)
        await backfill_posts(batch, limit)

    log.info("DONE in %.1f min", (time.time() - t0) / 60)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", choices=["catalog", "users", "posts", "all"], default="all")
    ap.add_argument("--batch", type=int, default=10000, help="rows per DB page / docs per push")
    ap.add_argument("--limit", type=int, default=None,
                    help="stop after N docs per type (the Phase 3 sizing sample)")
    ap.add_argument("--shards", type=int, default=1, help="total parallel processes")
    ap.add_argument("--shard", type=int, default=0, help="this process's index, 0..shards-1")
    ap.add_argument("--check", action="store_true", help="connectivity + counts + estimate, then exit")
    ap.add_argument("--restart", action="store_true", help="ignore checkpoints and start from the top")
    ap.add_argument("--only-with-work", action="store_true",
                    help="songs only: reindex just the rows that have a work_mbid, i.e. the "
                         "ones whose dedup_key the work backfill actually changed")
    # Without this, --index catalog always walks all seven types, so topping up the four
    # small user-created ones would mean re-paging 32M songs to reach them.
    ap.add_argument("--content-type", action="append", dest="content_types",
                    choices=sorted(CATALOG_TARGETS), default=None,
                    help="restrict --index catalog to these types (repeatable)")
    a = ap.parse_args()

    if a.shard >= a.shards:
        ap.error(f"--shard {a.shard} is out of range for --shards {a.shards}")

    if a.restart:
        import glob
        for path in glob.glob(f"{_CHECKPOINT_BASE}.*"):
            os.remove(path)

    if a.check:
        asyncio.run(preflight())
    else:
        chosen = ["catalog", "users", "posts"] if a.index == "all" else [a.index]
        asyncio.run(main(chosen, a.batch, a.limit, a.shard, a.shards, a.content_types,
                         a.only_with_work))
