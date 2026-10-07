"""Feed background jobs (normal queue).

For now: recompute a user's affinity for the artists they just reviewed (the discovery
bucket's seed). The global-hot-posts Beat job lands here too (step 3).
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core import feed_keys
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.redis import redis
from app.core.tasks import run_bg
from app.models.artist import Artist
from app.models.feed import ArtistAffinity, UserAffinity
from app.models.social import Review, ReviewArtist
from app.models.user import User, user_follows
from app.services.affinity import decayed_score_sql
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

_RECENCY_DECAY = 0.005  # per day since the user's last review of the artist
_GLOBAL_OVERFETCH = 4   # over-fetch factor so the per-artist diversity trim still fills the set


def affinity_score(avg_rating: float, review_count: int, catalog_size: int, days_since: float) -> float:
    """Discovery affinity: how strong is this user's taste for this artist.
    (avg_rating/5) * log(1+reviews)/log(1+catalog) * exp(-decay*days_since_last_review).
    catalog is floored at review_count so a stale/zero catalog_size can't push the ratio
    above 1, and the denominator is guarded against log(1)=0."""
    effective_catalog = max(catalog_size, review_count, 1)
    denom = math.log(1 + effective_catalog)
    coverage = math.log(1 + review_count) / denom if denom > 0 else 0.0
    return (avg_rating / 5.0) * coverage * math.exp(-_RECENCY_DECAY * max(days_since, 0.0))


def enqueue_artist_affinity_update(user_id: int, artist_ids) -> None:
    ids = [int(a) for a in artist_ids]
    if ids:
        run_bg(update_artist_affinity.delay, int(user_id), ids)


@celery_app.task(name="app.workers.feed_tasks.update_artist_affinity")
def update_artist_affinity(user_id: int, artist_ids) -> None:
    run_async(_update_artist_affinity(user_id, [int(a) for a in artist_ids]))


async def _update_artist_affinity(user_id: int, artist_ids: list[int]) -> None:
    if not artist_ids:
        return
    async with async_session_factory() as db:
        # Per-artist aggregates over the user's latest, non-deleted, scored reviews.
        rows = (await db.execute(
            select(
                ReviewArtist.artist_id,
                func.count().label("n"),
                func.avg(Review.stars).label("avg_stars"),
                func.max(Review.date_created).label("last_at"),
            )
            .join(Review, Review.id == ReviewArtist.review_id)
            .where(
                Review.user_id == user_id,
                ReviewArtist.artist_id.in_(artist_ids),
                Review.is_latest.is_(True),
                Review.is_deleted.is_(False),
                Review.stars.is_not(None),
            )
            .group_by(ReviewArtist.artist_id)
        )).all()
        if not rows:
            return

        catalog = dict((await db.execute(
            select(Artist.id, Artist.catalog_size).where(
                Artist.id.in_([r.artist_id for r in rows])
            )
        )).all())

        now = datetime.now(timezone.utc)
        for r in rows:
            days_since = (now - r.last_at).total_seconds() / 86400 if r.last_at else 0.0
            score = affinity_score(
                float(r.avg_stars or 0.0), int(r.n), int(catalog.get(r.artist_id, 0)), days_since
            )
            stmt = pg_insert(ArtistAffinity).values(
                user_id=user_id, artist_id=r.artist_id, score=score,
                review_count=int(r.n), last_reviewed_at=r.last_at,
            ).on_conflict_do_update(
                constraint="uq_artist_affinity_pair",
                set_={"score": score, "review_count": int(r.n), "last_reviewed_at": r.last_at},
            )
            await db.execute(stmt)
        await db.commit()
        logger.info("artist-affinity: user %d, %d artists updated", user_id, len(rows))


# Global viral set: top posts in the last window, capped per artist for diversity.

def diversify_by_artist(
    rows: list[tuple[int, float]],
    artists_by_review: dict[int, list[int]],
    max_per_artist: int,
    size: int,
) -> list[tuple[int, float]]:
    """Walk candidates in (already-sorted) order, keeping a post unless one of its artists
    has hit the cap. Posts with no artist (plain posts) are never capped. Pure for testing."""
    artist_count: dict[int, int] = defaultdict(int)
    chosen: list[tuple[int, float]] = []
    for review_id, score in rows:
        arts = artists_by_review.get(review_id, ())
        if arts and any(artist_count[a] >= max_per_artist for a in arts):
            continue
        for a in arts:
            artist_count[a] += 1
        chosen.append((review_id, score))
        if len(chosen) >= size:
            break
    return chosen


@celery_app.task(name="app.workers.feed_tasks.refresh_global_hot_posts")
def refresh_global_hot_posts() -> None:
    run_async(_refresh_global_hot_posts())


async def _refresh_global_hot_posts() -> None:
    window = datetime.now(timezone.utc) - timedelta(days=settings.GLOBAL_HOT_WINDOW_DAYS)
    size = settings.GLOBAL_HOT_SIZE
    async with async_session_factory() as db:
        # Over-fetch originals (posts, reviews AND replies - a ratio'd reply deserves to
        # trend) by popularity; the diversity trim narrows to `size`. Reposts are excluded:
        # they carry no own content/score, their popularity pools to the original.
        rows = [
            (rid, float(score)) for rid, score in (await db.execute(
                select(Review.id, Review.popularity_score)
                .where(
                    Review.date_created >= window,
                    Review.repost_of_id.is_(None),
                    Review.is_deleted.is_(False),
                    Review.is_latest.is_(True),
                )
                .order_by(Review.popularity_score.desc())
                .limit(size * _GLOBAL_OVERFETCH)
            )).all()
        ]
        artists_by_review: dict[int, list[int]] = defaultdict(list)
        if rows:
            for rid, aid in (await db.execute(
                select(ReviewArtist.review_id, ReviewArtist.artist_id)
                .where(ReviewArtist.review_id.in_([r for r, _ in rows]))
            )).all():
                artists_by_review[rid].append(aid)

    chosen = diversify_by_artist(rows, artists_by_review, settings.GLOBAL_HOT_MAX_PER_ARTIST, size)

    # Atomic swap: build a scratch ZSET, rename over the live key (readers never see a gap).
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(feed_keys.GLOBAL_HOT_TMP)
        if chosen:
            pipe.zadd(feed_keys.GLOBAL_HOT_TMP, {str(rid): score for rid, score in chosen})
            pipe.rename(feed_keys.GLOBAL_HOT_TMP, feed_keys.GLOBAL_HOT)
        else:
            pipe.delete(feed_keys.GLOBAL_HOT)  # nothing hot; don't keep serving a stale set
        await pipe.execute()
    logger.info("global-hot: %d candidates -> %d after diversity", len(rows), len(chosen))


# Fan-out-on-write (Phase 2). The materialized feeds are best-effort caches: a missed push
# self-heals on the next feed generation (rebuild-on-miss in app.services.feed), so these
# tasks only ever push to *active* users - those whose feed ZSET still exists (30d TTL).

def _chunks(items, size):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def _push_to_existing(keys: list[str], member: str, score: float, cap: int, ttl: int) -> int:
    """ZADD member into each key that already exists (active users), trim to `cap` newest by
    score, refresh TTL. Skips keys with no feed (inactive/never-generated). Returns push count."""
    pushed = 0
    for chunk in _chunks(keys, settings.FEED_FANOUT_CHUNK):
        async with redis.pipeline(transaction=False) as pipe:
            for k in chunk:
                pipe.exists(k)
            present = await pipe.execute()
        live = [k for k, ok in zip(chunk, present) if ok]
        if not live:
            continue
        async with redis.pipeline(transaction=False) as pipe:
            for k in live:
                pipe.zadd(k, {member: score})
                pipe.zremrangebyrank(k, 0, -(cap + 1))  # keep the top `cap` by score
                pipe.expire(k, ttl)
            await pipe.execute()
        pushed += len(live)
    return pushed


def enqueue_fanout_post(review_id: int) -> None:
    run_bg(fanout_post.delay, int(review_id))


@celery_app.task(name="app.workers.feed_tasks.fanout_post")
def fanout_post(review_id: int) -> None:
    run_async(_fanout_post(review_id))


async def _fanout_post(review_id: int) -> None:
    """Push a new post/review/repost/reply into the primary feed of the author's active
    followers. Celebrity authors are skipped (their content is pulled on read)."""
    async with async_session_factory() as db:
        review = await db.get(Review, review_id)
        if review is None or review.is_deleted or not review.is_latest:
            return
        author = await db.get(User, review.user_id)
        if author is None or author.followers_count >= settings.FEED_CELEBRITY_FOLLOWERS:
            return
        follower_ids = (await db.execute(
            select(user_follows.c.follower_id).where(user_follows.c.followed_id == review.user_id)
        )).scalars().all()
        score = review.date_created.timestamp()

    keys = [feed_keys.primary(int(f)) for f in follower_ids]
    pushed = await _push_to_existing(
        keys, str(review_id), score, settings.FEED_IN_NETWORK_MAX, settings.FEED_FANOUT_TTL_SEC
    )
    logger.info("fanout_post: review %d -> %d/%d active followers", review_id, pushed, len(keys))


def enqueue_fanout_network_like(liker_id: int, original_id: int) -> None:
    run_bg(fanout_network_like.delay, int(liker_id), int(original_id))


@celery_app.task(name="app.workers.feed_tasks.fanout_network_like")
def fanout_network_like(liker_id: int, original_id: int) -> None:
    run_async(_fanout_network_like(liker_id, original_id))


async def _fanout_network_like(liker_id: int, original_id: int) -> None:
    """Push a post the liker just liked into the network-likes feed of everyone who has the
    liker in their top-20 (the `fans` reverse index). Celebrity likers skip the push."""
    async with async_session_factory() as db:
        liker = await db.get(User, liker_id)
        if liker is None or liker.followers_count >= settings.FEED_NETWORK_LIKES_CELEBRITY_FOLLOWERS:
            return
        original = await db.get(Review, original_id)
        if original is None or original.is_deleted:
            return
        score = float(original.popularity_score)

    fans = await redis.zrange(feed_keys.fans(liker_id), 0, -1)
    if not fans:
        return
    keys = [feed_keys.network_likes(int(f)) for f in fans]
    pushed = await _push_to_existing(
        keys, str(original_id), score, settings.FEED_NETWORK_LIKES_MAX, settings.FEED_FANOUT_TTL_SEC
    )
    logger.info("fanout_network_like: review %d via liker %d -> %d/%d fans",
                original_id, liker_id, pushed, len(keys))


def enqueue_affinity_cache_sync(user_id: int) -> None:
    run_bg(sync_user_affinity_cache.delay, int(user_id))


@celery_app.task(name="app.workers.feed_tasks.sync_user_affinity_cache")
def sync_user_affinity_cache(user_id: int) -> None:
    run_async(_sync_user_affinity_cache(user_id))


async def _sync_user_affinity_cache(user_id: int) -> None:
    """Recompute a user's top-N affinity cache and reconcile the reverse `fans` index, so a
    later like by one of those accounts fans out to this user. Runs off the interaction tx."""
    async with async_session_factory() as db:
        rows = (await db.execute(
            select(UserAffinity.user_b, decayed_score_sql())
            .where(UserAffinity.user_a == user_id)
            .order_by(decayed_score_sql().desc())
            .limit(settings.FEED_TOP_AFFINITY_USERS)
        )).all()

    await _write_affinity_cache(user_id, {str(b): float(s) for b, s in rows})


async def _write_affinity_cache(user_id: int, new: dict[str, float]) -> None:
    """Store the user's top-N affinity ZSET and reconcile the reverse `fans` index: add this
    user to the fans of accounts newly in the set, remove from those that dropped out."""
    aff_key = feed_keys.affinity_scores(user_id)
    old_members = set(await redis.zrange(aff_key, 0, -1))
    new_members = set(new)
    ttl = settings.FEED_FANOUT_TTL_SEC

    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(aff_key)
        if new:
            pipe.zadd(aff_key, new)
            pipe.expire(aff_key, ttl)
        for b in new_members - old_members:   # this user newly follows b's taste -> add to b's fans
            pipe.zadd(feed_keys.fans(int(b)), {str(user_id): new[b]})
            pipe.expire(feed_keys.fans(int(b)), ttl)
        for b in old_members - new_members:   # dropped out of the top-N -> remove from b's fans
            pipe.zrem(feed_keys.fans(int(b)), str(user_id))
        await pipe.execute()
