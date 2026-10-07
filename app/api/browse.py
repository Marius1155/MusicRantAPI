"""Browse / discovery page (what the search screen shows when nothing is typed).

Three non-personalized sections, so the whole thing is CDN-cacheable:
  - featured: admin-curated cards across all types, ordered by popularity_score;
  - popular: the reviewable catalog types, interleaved round-robin so each type surfaces
    (a raw popularity sort would be all albums + songs), each ordered by popularity within;
  - hot_posts: the global viral set the feed already maintains in Valkey.

Card builders fire the lazy enrichment triggers (covers/Apple/photos) on surfacing, so a
cache-miss browse warms the catalog like any other list endpoint.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

from collections import defaultdict

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.featured import FEATURABLE
from app.api.reviews import build_review_response
from app.core import feed_keys
from app.core.cache import cache_public
from app.core.config import settings
from app.core.database import get_db
from app.core.redis import redis
from app.models.social import Review
from app.schemas.browse import BrowseEntry, BrowseResponse
from app.services.catalog.builders import (
    artist_summaries,
    event_series_summaries,
    event_summaries,
    music_video_summaries,
    performance_summaries,
    project_summaries,
    song_summaries,
)

router = APIRouter(tags=["browse"])

# content_type -> the BrowseEntry field that carries its summary.
_ENTRY_FIELD = {
    "songs": "song",
    "projects": "project",
    "artists": "artist",
    "music_videos": "music_video",
    "performance_videos": "performance",
    "events": "event",
    "event_series": "event_series",
}

# "Popular now" mixes the reviewable types only (no artists / series), in this round-robin order.
_POPULAR_TYPES = ["projects", "songs", "music_videos", "performance_videos", "events"]


async def _summaries(db: AsyncSession, content_type: str, rows: list):
    if content_type == "songs":
        return await song_summaries(db, rows)
    if content_type == "projects":
        return await project_summaries(db, rows)
    if content_type == "artists":
        return artist_summaries(rows)
    if content_type == "music_videos":
        return music_video_summaries(rows)
    if content_type == "performance_videos":
        return performance_summaries(rows)
    if content_type == "events":
        return event_summaries(rows)
    if content_type == "event_series":
        return event_series_summaries(rows)
    return []


async def _entries(db: AsyncSession, items: list[tuple[str, object, str | None]]) -> list[BrowseEntry]:
    """items = [(content_type, row, featured_message|None), ...] in display order. Builds
    each type's summaries once (batched, enrichment fired once) and emits in order."""
    by_type: dict[str, list] = defaultdict(list)
    for ct, row, _ in items:
        by_type[ct].append(row)
    summaries: dict[tuple[str, int], object] = {}
    for ct, rows in by_type.items():
        try:
            built = await _summaries(db, ct, rows)
        except Exception:
            logger.warning("browse summaries failed for %s; skipping", ct, exc_info=True)
            continue
        for row, summ in zip(rows, built):
            summaries[(ct, row.id)] = summ
    out = []
    for ct, row, msg in items:
        if (ct, row.id) not in summaries:
            continue
        out.append(BrowseEntry(content_type=ct, featured_message=msg,
                               **{_ENTRY_FIELD[ct]: summaries[(ct, row.id)]}))
    return out


async def _featured(db: AsyncSession, limit: int) -> list[BrowseEntry]:
    candidates: list[tuple[float, str, object]] = []
    for ct, model in FEATURABLE.items():
        rows = (await db.execute(
            select(model).where(model.is_featured.is_(True))
            .order_by(model.popularity_score.desc(), model.id.desc()).limit(limit)
        )).scalars().all()
        candidates.extend((r.popularity_score or 0.0, ct, r) for r in rows)
    candidates.sort(key=lambda c: c[0], reverse=True)
    items = [(ct, r, r.featured_message or "") for _, ct, r in candidates[:limit]]
    return await _entries(db, items)


def interleave_round_robin(per_type: dict[str, list], order: list[str], limit: int) -> list[tuple[str, object]]:
    """Take each type's next item in turn (types in `order`), preserving per-type order,
    until `limit` is reached. Sparse types simply contribute fewer items."""
    out: list[tuple[str, object]] = []
    idx = 0
    while len(out) < limit:
        progressed = False
        for ct in order:
            rows = per_type.get(ct, [])
            if idx < len(rows):
                out.append((ct, rows[idx]))
                progressed = True
                if len(out) >= limit:
                    break
        if not progressed:
            break
        idx += 1
    return out


async def _popular(db: AsyncSession, limit: int) -> list[BrowseEntry]:
    per_type: dict[str, list] = {}
    for ct in _POPULAR_TYPES:
        model = FEATURABLE[ct]
        per_type[ct] = (await db.execute(
            # id, not star_average, as the tiebreak: a second sort key the popularity index
            # can't serve turns this into a sort of every candidate row.
            select(model).where(model.popularity_score > 0)
            .order_by(model.popularity_score.desc(), model.id.desc())
            .limit(limit)
        )).scalars().all()
    items = [(ct, row, None) for ct, row in interleave_round_robin(per_type, _POPULAR_TYPES, limit)]
    return await _entries(db, items)


async def _hot_posts(db: AsyncSession, limit: int):
    ids = [int(i) for i in await redis.zrevrange(feed_keys.GLOBAL_HOT, 0, limit - 1)]
    if not ids:
        return []
    rows = (await db.execute(
        select(Review).where(Review.id.in_(ids), Review.is_deleted.is_(False), Review.is_latest.is_(True))
    )).scalars().all()
    by_id = {r.id: r for r in rows}
    ordered = [by_id[i] for i in ids if i in by_id]
    return [await build_review_response(db, r) for r in ordered]


@router.get("/browse", response_model=BrowseResponse, dependencies=[Depends(cache_public())])
async def browse(db: AsyncSession = Depends(get_db)):
    return BrowseResponse(
        featured=await _featured(db, settings.BROWSE_FEATURED_SIZE),
        popular=await _popular(db, settings.BROWSE_POPULAR_SIZE),
        hot_posts=await _hot_posts(db, settings.BROWSE_HOT_POSTS_SIZE),
    )
