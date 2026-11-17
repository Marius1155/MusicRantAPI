"""Feed assembly (Phase 1, pull-based).

Stage 1 collects a candidate pool from five buckets (in-network, affinity-authored,
network-likes, discovery, global viral), Stage 2 ranks it, Stage 3 filters + diversifies and stores the
ranked id list in Redis to serve a page at a time. A reply's parent is embedded when the
row is hydrated (ReviewResponse.parent), so replies carry their context without a separate
feed row.

Phase 1 pulls every bucket from Postgres / the existing Redis sets at generation time. The
bucket readers are written so Phase 2 can swap in fan-out-on-write ZSETs with this logic as
the rebuild-on-miss fallback. No N+1: each step is one batched query.
"""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import feed_keys
from app.core.config import settings
from app.core.redis import redis
from app.models.artist import ArtistSimilarity
from app.models.feed import ArtistAffinity, UserAffinity
from app.models.social import Review, ReviewArtist, review_likes
from app.models.user import User, UserBlock, UserMute, user_follows
from app.services.affinity import affinity_multiplier, decayed_score, decayed_score_sql

# Bucket labels (also the keys into the weight table).
IN_NETWORK = "in_network"
AFFINITY_AUTHORED = "affinity_authored"
NETWORK_LIKES = "network_likes"
DISCOVERY = "discovery"
GLOBAL = "global"

_BUCKET_WEIGHT = {
    IN_NETWORK: lambda: settings.FEED_BUCKET_WEIGHT_IN_NETWORK,
    AFFINITY_AUTHORED: lambda: settings.FEED_BUCKET_WEIGHT_AFFINITY_AUTHORED,
    NETWORK_LIKES: lambda: settings.FEED_BUCKET_WEIGHT_NETWORK_LIKES,
    DISCOVERY: lambda: settings.FEED_BUCKET_WEIGHT_DISCOVERY,
    GLOBAL: lambda: settings.FEED_BUCKET_WEIGHT_GLOBAL,
}


@dataclass
class Candidate:
    row: Review            # the candidate row (a repost, or the post/review itself)
    original: Review       # the content to rank/render (== row unless row is a repost)
    source: str            # bucket label

    @property
    def author_id(self) -> int:
        return self.row.user_id          # the reposter, for reposts

    @property
    def original_id(self) -> int:
        return self.original.id          # dedup + seen key (the underlying content)


# Ranking (pure, unit-tested)

def recency(hours_old: float) -> float:
    return 1.0 / (1.0 + settings.FEED_RECENCY_DECAY_K * max(hours_old, 0.0))


def rank_score(popularity: float, affinity: float, bucket_weight: float,
               recency_factor: float, content_boost: float) -> float:
    return popularity * (1.0 + affinity) * bucket_weight * recency_factor * content_boost


# Stage 1 - candidate collection

async def collect_candidates(db: AsyncSession, user_id: int) -> list[tuple[int, str]]:
    """Return [(review_id, source)] in bucket-priority order (in-network first). Each id is a
    candidate ROW id (a repost id stays a repost). Dedup happens after hydration."""
    out: list[tuple[int, str]] = []
    out += [(i, IN_NETWORK) for i in await _in_network(db, user_id)]
    out += [(i, AFFINITY_AUTHORED) for i in await _affinity_authored(db, user_id)]
    out += [(i, NETWORK_LIKES) for i in await _network_likes(db, user_id)]
    out += [(i, DISCOVERY) for i in await _discovery(db, user_id)]
    out += [(i, GLOBAL) for i in await _global_viral()]
    return out


async def _in_network(db: AsyncSession, user_id: int) -> list[int]:
    """In-network = the materialized primary feed (fan-out-on-write) for non-celebrity
    follows, plus celebrities pulled live (they're never fanned out). Rebuilds the primary
    ZSET from Postgres on a miss (inactive user / expired feed) so nothing is lost."""
    key = feed_keys.primary(user_id)
    ids = [int(i) for i in await redis.zrevrange(key, 0, settings.FEED_IN_NETWORK_MAX - 1)]
    if ids:
        await redis.expire(key, settings.FEED_FANOUT_TTL_SEC)  # active: keep the feed warm
    else:
        ids = await _rebuild_primary(db, user_id)
    celebrity = await _celebrity_posts(db, user_id)
    return list(dict.fromkeys(ids + celebrity))  # primary first, then celebrity; deduped


async def _rebuild_primary(db: AsyncSession, user_id: int) -> list[int]:
    """Repopulate feed:{uid}:primary from Postgres: posts/reviews/reposts/replies by
    non-celebrity follows in the window (celebrities are pulled live, not materialized)."""
    followed = select(user_follows.c.followed_id).where(user_follows.c.follower_id == user_id)
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_IN_NETWORK_DAYS)
    rows = (await db.execute(
        select(Review.id, Review.date_created)
        .join(User, User.id == Review.user_id)
        .where(
            Review.user_id.in_(followed),
            Review.is_deleted.is_(False),
            Review.is_latest.is_(True),
            Review.date_created >= window,
            User.followers_count < settings.FEED_CELEBRITY_FOLLOWERS,
        )
        .order_by(Review.date_created.desc())
        .limit(settings.FEED_IN_NETWORK_MAX)
    )).all()
    key = feed_keys.primary(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(key)
        if rows:
            pipe.zadd(key, {str(rid): dt.timestamp() for rid, dt in rows})
        pipe.expire(key, settings.FEED_FANOUT_TTL_SEC)
        await pipe.execute()
    return [rid for rid, _ in rows]


async def _celebrity_posts(db: AsyncSession, user_id: int) -> list[int]:
    """Recent posts/reviews/replies by followed celebrities (followers >= threshold), pulled
    on read rather than fanned out to avoid a huge write per celebrity post."""
    followed = select(user_follows.c.followed_id).where(user_follows.c.follower_id == user_id)
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_CELEBRITY_DAYS)
    rows = (await db.execute(
        select(Review.id)
        .join(User, User.id == Review.user_id)
        .where(
            Review.user_id.in_(followed),
            User.followers_count >= settings.FEED_CELEBRITY_FOLLOWERS,
            Review.is_deleted.is_(False),
            Review.is_latest.is_(True),
            Review.date_created >= window,
        )
        .order_by(Review.date_created.desc())
        .limit(settings.FEED_CELEBRITY_MAX)
    )).scalars().all()
    return list(rows)


async def _affinity_authored(db: AsyncSession, user_id: int) -> list[int]:
    """Recent posts authored by the user's top-affinity accounts they do NOT follow (followed
    ones are already in-network). Pull-based."""
    followed = select(user_follows.c.followed_id).where(user_follows.c.follower_id == user_id)
    top = (
        select(UserAffinity.user_b)
        .where(UserAffinity.user_a == user_id, UserAffinity.user_b.not_in(followed))
        .order_by(decayed_score_sql().desc())
        .limit(settings.FEED_TOP_AFFINITY_USERS)
    )
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_AFFINITY_AUTHORED_DAYS)
    rows = (await db.execute(
        select(Review.id)
        .where(
            Review.user_id.in_(top),
            Review.is_deleted.is_(False),
            Review.is_latest.is_(True),
            Review.date_created >= window,
        )
        .order_by(Review.date_created.desc())
        .limit(settings.FEED_AFFINITY_AUTHORED_MAX)
    )).scalars().all()
    return list(rows)


async def _network_likes(db: AsyncSession, user_id: int) -> list[int]:
    """Posts the user's top-affinity accounts liked - from the materialized network_likes
    ZSET (fan-out-on-like), rebuilt from Postgres on a miss."""
    key = feed_keys.network_likes(user_id)
    ids = [int(i) for i in await redis.zrevrange(key, 0, settings.FEED_NETWORK_LIKES_MAX - 1)]
    if ids:
        await redis.expire(key, settings.FEED_FANOUT_TTL_SEC)
        return ids
    return await _rebuild_network_likes(db, user_id)


async def _rebuild_network_likes(db: AsyncSession, user_id: int) -> list[int]:
    """Repopulate feed:{uid}:network_likes: posts liked by the user's top-affinity accounts
    (review_likes records the like on the original, so these are always originals)."""
    top = select(UserAffinity.user_b).where(
        UserAffinity.user_a == user_id
    ).order_by(decayed_score_sql().desc()).limit(settings.FEED_TOP_AFFINITY_USERS)
    liked = select(review_likes.c.review_id).where(review_likes.c.user_id.in_(top))
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_NETWORK_LIKES_DAYS)
    rows = (await db.execute(
        select(Review.id, Review.popularity_score)
        .where(
            Review.id.in_(liked),
            Review.is_deleted.is_(False),
            Review.is_latest.is_(True),
            Review.date_created >= window,
        )
        .order_by(Review.popularity_score.desc())
        .limit(settings.FEED_NETWORK_LIKES_MAX)
    )).all()
    key = feed_keys.network_likes(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(key)
        if rows:
            pipe.zadd(key, {str(rid): float(score) for rid, score in rows})
        pipe.expire(key, settings.FEED_FANOUT_TTL_SEC)
        await pipe.execute()
    return [rid for rid, _ in rows]


async def _discovery(db: AsyncSession, user_id: int) -> list[int]:
    """Top artist affinities -> their most-similar artists -> those artists' hot reviews.
    Empty when the user has no artist affinity yet (e.g. brand-new account) - that's fine,
    the other buckets carry the feed until they review something."""
    top_artists = (await db.execute(
        select(ArtistAffinity.artist_id).where(ArtistAffinity.user_id == user_id)
        .order_by(ArtistAffinity.score.desc()).limit(settings.FEED_DISCOVERY_TOP_ARTISTS)
    )).scalars().all()
    if not top_artists:
        return []

    # Most-similar artists per seed (top-K already trimmed by Jaccard in the nightly job;
    # we take the strongest few of those).
    sim_rows = (await db.execute(
        select(ArtistSimilarity.artist_id, ArtistSimilarity.other_artist_id, ArtistSimilarity.score)
        .where(ArtistSimilarity.artist_id.in_(top_artists))
        .order_by(ArtistSimilarity.artist_id, ArtistSimilarity.score.desc())
    )).all()
    per_seed: dict[int, int] = defaultdict(int)
    similar: list[int] = []
    for seed, other, _ in sim_rows:
        if per_seed[seed] < settings.FEED_DISCOVERY_SIMILAR_PER_ARTIST:
            per_seed[seed] += 1
            similar.append(other)
    if not similar:
        return []

    ids: list[int] = []
    seen: set[int] = set()
    for artist_id in dict.fromkeys(similar):  # dedup, keep order
        for rid in await hot_reviews_for_artist(db, artist_id):
            if rid not in seen:
                seen.add(rid)
                ids.append(rid)
    return ids


# Stands in for "this artist has no reviews" in the hot-reviews cache (ids start at 1).
_NO_REVIEWS = "0"
_NO_REVIEWS_TTL_SEC = 900


def _hot_ids(cached) -> list[int]:
    return [int(i) for i in cached if i != _NO_REVIEWS]


async def _query_hot_reviews(db: AsyncSession, artist_id: int, limit: int) -> list[tuple[int, float]]:
    """Top `limit` reviews of one artist's music by popularity, with their scores."""
    rows = (await db.execute(
        select(Review.id, Review.popularity_score)
        .join(ReviewArtist, ReviewArtist.review_id == Review.id)
        .where(
            ReviewArtist.artist_id == artist_id,
            Review.is_latest.is_(True),
            Review.is_deleted.is_(False),
            Review.stars.is_not(None),
        )
        .order_by(Review.popularity_score.desc())
        .limit(limit)
    )).all()
    return [(rid, float(score)) for rid, score in rows]


async def hot_reviews_for_artist(db: AsyncSession, artist_id: int) -> list[int]:
    """The discovery leaf: top reviews of an artist's music, served from a Redis ZSET cache
    (artist:{id}:hot_reviews, 24h TTL). On a miss, one request takes a short lock and
    populates it; the rest briefly wait then read, falling back to Postgres if it's slow."""
    want = settings.FEED_DISCOVERY_REVIEWS_PER_ARTIST
    key = feed_keys.artist_hot_reviews(artist_id)

    cached = await redis.zrevrange(key, 0, want - 1)
    if cached:
        return _hot_ids(cached)

    lock = feed_keys.artist_hot_reviews_lock(artist_id)
    if await redis.set(lock, 1, nx=True, ex=30):
        try:
            top = await _query_hot_reviews(db, artist_id, settings.FEED_ARTIST_HOT_REVIEWS_SIZE)
            # An artist nobody has reviewed is cached too (a marker, for a shorter time).
            # Otherwise every feed build re-queried each such artist, and builds running at
            # the same moment each sat out the 2s lock wait below, per artist.
            members = {str(rid): score for rid, score in top} or {_NO_REVIEWS: -1.0}
            ttl = settings.FEED_ARTIST_HOT_REVIEWS_TTL_SEC if top else _NO_REVIEWS_TTL_SEC
            async with redis.pipeline(transaction=True) as pipe:
                pipe.delete(key)
                pipe.zadd(key, members)
                pipe.expire(key, ttl)
                await pipe.execute()
            return [rid for rid, _ in top[:want]]
        finally:
            await redis.delete(lock)

    # Someone else is populating: wait briefly, then read; if still cold, hit Postgres.
    for _ in range(10):
        await asyncio.sleep(0.2)
        cached = await redis.zrevrange(key, 0, want - 1)
        if cached:
            return _hot_ids(cached)
    return [rid for rid, _ in await _query_hot_reviews(db, artist_id, want)]


async def _global_viral() -> list[int]:
    ids = await redis.zrevrange(feed_keys.GLOBAL_HOT, 0, settings.FEED_GLOBAL_MAX - 1)
    return [int(i) for i in ids]


# Stage 3 core decisions (pure, unit-tested)

def dedup_candidates(
    raw: list[tuple[int, str]], rows: dict[int, Review], originals: dict[int, Review]
) -> list[Candidate]:
    """Resolve each raw (row_id, source) to a Candidate, deduped by effective-original,
    keeping the first (highest-priority bucket) occurrence. A repost resolves to its target."""
    candidates: list[Candidate] = []
    seen_originals: set[int] = set()
    for rid, source in raw:
        row = rows.get(rid)
        if row is None:
            continue
        original = row if row.repost_of_id is None else originals.get(row.repost_of_id)
        if original is None or original.id in seen_originals:
            continue
        seen_originals.add(original.id)
        candidates.append(Candidate(row=row, original=original, source=source))
    return candidates


def passes_hard_filters(
    c: Candidate, blocked: set[int], muted: set[int], seen_ids: set[str], user_id: int
) -> bool:
    """Drop blocked/muted (either the reposter or the original author), already-seen,
    own content, and deleted or superseded rows."""
    return (
        c.author_id not in blocked and c.original.user_id not in blocked
        and c.author_id not in muted and c.original.user_id not in muted
        and c.author_id != user_id and c.original.user_id != user_id
        and not c.row.is_deleted and not c.original.is_deleted
        and c.row.is_latest and c.original.is_latest
    )


def select_diverse(
    ranked: list[Candidate], artists_by_review: dict[int, list[int]]
) -> list[Candidate]:
    """Cap per author and (for reviews) per artist; a review counts for all its artists."""
    author_count: dict[int, int] = defaultdict(int)
    artist_count: dict[int, int] = defaultdict(int)
    result: list[Candidate] = []
    for c in ranked:
        if author_count[c.author_id] >= settings.FEED_MAX_PER_AUTHOR:
            continue
        arts = artists_by_review.get(c.original_id, ())
        if arts and any(artist_count[a] >= settings.FEED_MAX_PER_ARTIST for a in arts):
            continue
        author_count[c.author_id] += 1
        for a in arts:
            artist_count[a] += 1
        result.append(c)
    return result


# Stage 3 helpers - block/mute + seen

async def _blocked_and_muted(db: AsyncSession, user_id: int) -> tuple[set[int], set[int]]:
    blocked: set[int] = set()
    for blocker, blocked_id in (await db.execute(
        select(UserBlock.blocker_id, UserBlock.blocked_id).where(
            or_(UserBlock.blocker_id == user_id, UserBlock.blocked_id == user_id)
        )
    )).all():
        blocked.add(blocked_id if blocker == user_id else blocker)
    muted = set((await db.execute(
        select(UserMute.muted_id).where(UserMute.muter_id == user_id)
    )).scalars().all())
    return blocked, muted


async def get_seen(user_id: int) -> set[str]:
    return set(await redis.zrange(feed_keys.seen(user_id), 0, -1))


async def mark_seen(user_id: int, original_ids: list[int]) -> None:
    if not original_ids:
        return
    now = time.time()
    key = feed_keys.seen(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.zadd(key, {str(i): now for i in original_ids})
        # trim oldest beyond the cap (keep the newest FEED_SEEN_MAX)
        pipe.zremrangebyrank(key, 0, -(settings.FEED_SEEN_MAX + 1))
        await pipe.execute()


# Generation

async def generate_feed(db: AsyncSession, user_id: int) -> int:
    """Build the ranked feed and store it in Redis. Returns its new version token."""
    raw = await collect_candidates(db, user_id)

    # Hydrate candidate rows + the originals reposts point at, in two batched reads.
    row_ids = {rid for rid, _ in raw}
    rows = {r.id: r for r in (await db.execute(
        select(Review).where(Review.id.in_(row_ids))
    )).scalars().all()}
    repost_targets = {r.repost_of_id for r in rows.values() if r.repost_of_id is not None}
    originals = dict(rows)
    missing_targets = repost_targets - originals.keys()
    if missing_targets:
        originals.update({o.id: o for o in (await db.execute(
            select(Review).where(Review.id.in_(missing_targets))
        )).scalars().all()})

    candidates = dedup_candidates(raw, rows, originals)

    # Hard filters: blocked/muted (either party), already-seen, self, deleted.
    blocked, muted = await _blocked_and_muted(db, user_id)
    already_seen = await get_seen(user_id)
    filtered = [c for c in candidates if passes_hard_filters(c, blocked, muted, already_seen, user_id)]

    # Ranking: affinity prefetched in one query (author = reposter for reposts), decayed on
    # read so a cold pair fades even if it was never written again.
    author_ids = {c.author_id for c in filtered}
    now = datetime.now(timezone.utc)
    affinity = {
        ub: decayed_score(sc, ua, now) for ub, sc, ua in (await db.execute(
            select(UserAffinity.user_b, UserAffinity.score, UserAffinity.updated_at).where(
                UserAffinity.user_a == user_id, UserAffinity.user_b.in_(author_ids or {-1})
            )
        )).all()
    }

    def score(c: Candidate) -> float:
        hours_old = (now - c.row.date_created).total_seconds() / 3600
        boost = settings.FEED_CONTENT_BOOST if (
            c.source == DISCOVERY and c.original.content_type is not None
        ) else 1.0
        # squash the decayed affinity into the (1 + affinity) factor rank_score expects
        affinity_factor = affinity_multiplier(affinity.get(c.author_id, 0.0)) - 1.0
        return rank_score(
            c.original.popularity_score, affinity_factor,
            _BUCKET_WEIGHT[c.source](), recency(hours_old), boost,
        )

    filtered.sort(key=score, reverse=True)

    ranked = await _diversify(db, filtered)

    # Store the ranked candidate-row ids; bump the version token.
    key = feed_keys.current_feed(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(key)
        if ranked:
            pipe.rpush(key, *[f"{c.row.id}:{c.source}" for c in ranked])
        pipe.expire(key, settings.FEED_TTL_SEC)
        pipe.incr(feed_keys.feed_version(user_id))
        results = await pipe.execute()
    return int(results[-1])


async def _diversify(db: AsyncSession, ranked: list[Candidate]) -> list[Candidate]:
    """Cap per author and (for reviews) per artist. A review counts for all its artists."""
    review_originals = [c.original_id for c in ranked if c.original.content_type is not None]
    artists_by_review: dict[int, list[int]] = defaultdict(list)
    if review_originals:
        for rid, aid in (await db.execute(
            select(ReviewArtist.review_id, ReviewArtist.artist_id)
            .where(ReviewArtist.review_id.in_(review_originals))
        )).all():
            artists_by_review[rid].append(aid)
    return select_diverse(ranked, artists_by_review)


# Serving

async def serve(
    db: AsyncSession, user_id: int, cursor: int, refresh: bool
) -> tuple[list[Review], int | None, int, dict[int, str]]:
    """Return (ordered Review rows for this page, next_cursor, feed_version, source per row id).

    refresh or a missing/expired feed regenerates (and resets to page 0). The seen set
    persists across refreshes so the user doesn't loop over the same posts."""
    key = feed_keys.current_feed(user_id)
    if refresh:
        await redis.delete(key)
        cursor = 0

    version = await _ensure_feed(db, user_id, key)

    page = settings.FEED_PAGE_SIZE
    entries = await redis.lrange(key, cursor, cursor + page - 1)
    if not entries:
        return [], None, version, {}

    parsed: list[tuple[int, str | None]] = []
    for e in entries:
        rid, _, src = e.partition(":")
        parsed.append((int(rid), src or None))

    rows = {r.id: r for r in (await db.execute(
        select(Review).where(Review.id.in_([rid for rid, _ in parsed]))
    )).scalars().all()}
    ordered = [rows[rid] for rid, _ in parsed if rid in rows]
    sources = {rid: src for rid, src in parsed if rid in rows and src is not None}

    await mark_seen(user_id, [r.repost_of_id or r.id for r in ordered])

    next_cursor = cursor + page if len(entries) == page else None
    return ordered, next_cursor, version, sources


async def network_likers(
    db: AsyncSession, user_id: int, review_ids: list[int]
) -> dict[int, tuple[User, int]]:
    if not review_ids:
        return {}
    top = (await db.execute(
        select(UserAffinity.user_b).where(UserAffinity.user_a == user_id)
        .order_by(decayed_score_sql().desc()).limit(settings.FEED_TOP_AFFINITY_USERS)
    )).scalars().all()
    if not top:
        return {}
    rank = {uid: i for i, uid in enumerate(top)}
    like_rows = (await db.execute(
        select(review_likes.c.review_id, review_likes.c.user_id).where(
            review_likes.c.review_id.in_(review_ids),
            review_likes.c.user_id.in_(top),
        )
    )).all()
    by_review: dict[int, list[int]] = defaultdict(list)
    for rid, uid in like_rows:
        by_review[rid].append(uid)
    if not by_review:
        return {}
    chosen = {rid: min(uids, key=lambda u: rank.get(u, 1_000_000)) for rid, uids in by_review.items()}
    users = {u.id: u for u in (await db.execute(
        select(User).where(User.id.in_(set(chosen.values())))
    )).scalars().all()}
    result: dict[int, tuple[User, int]] = {}
    for rid, uid in chosen.items():
        u = users.get(uid)
        if u is not None:
            result[rid] = (u, len(by_review[rid]) - 1)
    return result


async def _ensure_feed(db: AsyncSession, user_id: int, key: str) -> int:
    """Generate the feed if it isn't cached; return the current version token."""
    if await redis.exists(key):
        v = await redis.get(feed_keys.feed_version(user_id))
        return int(v) if v is not None else 0
    return await generate_feed(db, user_id)


# "Following" timeline: plain reverse-chronological, no ranking/Redis (distinct from the
# personalized feed above). Keyset-paginated by review id so new posts don't shift pages.

async def following_feed(
    db: AsyncSession, user_id: int, *, cursor: int | None = None, limit: int = 20
) -> list[Review]:
    """Everything the people you follow post, newest first: posts, reviews, reposts AND
    their replies. Muted authors are excluded; blocked users are already off the follow
    graph. id order == creation order, so `id < cursor` walks back through the timeline
    stably."""
    # Per followed account, its newest posts through (user_id, id); then the newest of those.
    # Asked as one "posts by anyone I follow, newest first, limit N", Postgres walks the whole
    # table from the newest post down until it has found N by followed accounts: measured at
    # 24s on 8M posts for someone following 7 people, 4ms this way.
    muted = select(UserMute.muted_id).where(UserMute.muter_id == user_id)
    followed = (
        select(user_follows.c.followed_id)
        .where(user_follows.c.follower_id == user_id, user_follows.c.followed_id.not_in(muted))
        .subquery("f")
    )
    newest = select(Review.id).where(
        Review.user_id == followed.c.followed_id,
        Review.is_deleted.is_(False),
        Review.is_latest.is_(True),
    )
    if cursor is not None:
        newest = newest.where(Review.id < cursor)
    newest = newest.order_by(Review.id.desc()).limit(limit).lateral("r")
    ids = (
        select(newest.c.id)
        .select_from(followed.join(newest, true()))
        .order_by(newest.c.id.desc())
        .limit(limit)
    )
    stmt = select(Review).where(Review.id.in_(ids)).order_by(Review.id.desc())
    return list((await db.execute(stmt)).scalars())
