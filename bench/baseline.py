"""Naive "pure SQL, no cache" feed — the baseline arm.

Produces the SAME five-bucket ranked feed as app.services.feed, but every bucket is
computed live from Postgres on each request: no materialized fan-out ZSETs, no global-hot
set, no precomputed artist similarity (Jaccard is recomputed here), no hot-review cache.

It deliberately REUSES the real service's pure ranking/dedup/diversify functions and its
already-pure-SQL bucket readers (_affinity_authored, _celebrity_posts, _query_hot_reviews,
_blocked_and_muted, _diversify) so the only difference vs the warm arm is *where the
candidates come from* — making the latency gap attributable to caching, not to a different
algorithm.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import ARRAY, Integer, bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.feed import ArtistAffinity, UserAffinity
from app.models.social import Review, review_likes
from app.models.user import User, user_follows
from app.services import feed as fs
from app.services.affinity import affinity_multiplier, decayed_score, decayed_score_sql


async def naive_in_primary(db: AsyncSession, user_id: int) -> list[int]:
    """Live equivalent of the materialized primary ZSET: non-celebrity follows' recent posts."""
    followed = select(user_follows.c.followed_id).where(user_follows.c.follower_id == user_id)
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_IN_NETWORK_DAYS)
    return list((await db.execute(
        select(Review.id)
        .join(User, User.id == Review.user_id)
        .where(
            Review.user_id.in_(followed),
            Review.is_deleted.is_(False),
            Review.date_created >= window,
            User.followers_count < settings.FEED_CELEBRITY_FOLLOWERS,
        )
        .order_by(Review.date_created.desc())
        .limit(settings.FEED_IN_NETWORK_MAX)
    )).scalars().all())


async def naive_in_network(db: AsyncSession, user_id: int) -> list[int]:
    """Primary (live) + celebrities pulled live (same celebrity path as the warm arm)."""
    primary = await naive_in_primary(db, user_id)
    celebrity = await fs._celebrity_posts(db, user_id)
    return list(dict.fromkeys(primary + celebrity))


async def naive_network_likes(db: AsyncSession, user_id: int) -> list[int]:
    """Live equivalent of the network_likes ZSET: posts liked by the user's top-affinity
    accounts, ranked by popularity."""
    top = (
        select(UserAffinity.user_b)
        .where(UserAffinity.user_a == user_id)
        .order_by(decayed_score_sql().desc())
        .limit(settings.FEED_TOP_AFFINITY_USERS)
    )
    liked = select(review_likes.c.review_id).where(review_likes.c.user_id.in_(top))
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_NETWORK_LIKES_DAYS)
    rows = (await db.execute(
        select(Review.id)
        .where(
            Review.id.in_(liked),
            Review.is_deleted.is_(False),
            Review.date_created >= window,
        )
        .order_by(Review.popularity_score.desc())
        .limit(settings.FEED_NETWORK_LIKES_MAX)
    )).scalars().all()
    return list(rows)


# Live Jaccard similarity: the work the weekly job precomputes into artist_similarity.
# For the given seed artists, find each seed's most-similar artists by shared-fan Jaccard
# over artist_affinity, top-K per seed.
_JACCARD_SQL = text("""
WITH seeds AS (
  SELECT unnest(:seeds ::int[]) AS artist_id
),
seed_fans AS (
  SELECT aa.artist_id AS seed, aa.user_id
  FROM artist_affinity aa JOIN seeds s ON s.artist_id = aa.artist_id
),
cooc AS (
  SELECT sf.seed, aa.artist_id AS other, count(*) AS shared
  FROM seed_fans sf
  JOIN artist_affinity aa ON aa.user_id = sf.user_id AND aa.artist_id <> sf.seed
  GROUP BY sf.seed, aa.artist_id
),
needed AS (
  SELECT seed AS artist_id FROM cooc UNION SELECT other FROM cooc
),
fan_counts AS (
  SELECT aa.artist_id, count(*) c FROM artist_affinity aa
  JOIN needed n ON n.artist_id = aa.artist_id GROUP BY aa.artist_id
),
scored AS (
  SELECT c.seed, c.other,
         c.shared::float / (fs.c + fo.c - c.shared) AS jac,
         row_number() OVER (PARTITION BY c.seed
           ORDER BY c.shared::float / (fs.c + fo.c - c.shared) DESC) rn
  FROM cooc c
  JOIN fan_counts fs ON fs.artist_id = c.seed
  JOIN fan_counts fo ON fo.artist_id = c.other
)
SELECT seed, other FROM scored WHERE rn <= :nsim ORDER BY seed, jac DESC
""").bindparams(bindparam("seeds", type_=ARRAY(Integer)))


async def naive_top_artists(db: AsyncSession, user_id: int) -> list[int]:
    """disc_seed: the user's top artist affinities (identical to the warm arm)."""
    return list((await db.execute(
        select(ArtistAffinity.artist_id).where(ArtistAffinity.user_id == user_id)
        .order_by(ArtistAffinity.score.desc()).limit(settings.FEED_DISCOVERY_TOP_ARTISTS)
    )).scalars().all())


async def naive_similar_artists(db: AsyncSession, seeds: list[int]) -> list[int]:
    """disc_similar: LIVE Jaccard top-K similar artists for the seeds (no precompute)."""
    if not seeds:
        return []
    rows = (await db.execute(_JACCARD_SQL, {
        "seeds": seeds,
        "nsim": settings.FEED_DISCOVERY_SIMILAR_PER_ARTIST,
    })).all()
    return list(dict.fromkeys(other for _seed, other in rows))


async def naive_hot_reviews(db: AsyncSession, similar: list[int]) -> list[int]:
    """disc_hotreviews: each similar artist's hot reviews, queried live (no cache)."""
    ids: list[int] = []
    seen: set[int] = set()
    for artist_id in similar:
        for rid, _score in await fs._query_hot_reviews(
            db, artist_id, settings.FEED_DISCOVERY_REVIEWS_PER_ARTIST
        ):
            if rid not in seen:
                seen.add(rid)
                ids.append(rid)
    return ids


async def naive_discovery(db: AsyncSession, user_id: int) -> list[int]:
    """Top artist affinities -> LIVE Jaccard similar artists -> those artists' hot reviews."""
    seeds = await naive_top_artists(db, user_id)
    if not seeds:
        return []
    similar = await naive_similar_artists(db, seeds)
    if not similar:
        return []
    return await naive_hot_reviews(db, similar)


async def naive_global(db: AsyncSession, user_id: int) -> list[int]:
    """Live equivalent of the global-hot ZSET (the 15-min Beat job): recent posts by
    popularity, diversified to max 3/author, top FEED_GLOBAL_MAX."""
    window = datetime.now(timezone.utc) - timedelta(days=settings.FEED_CELEBRITY_DAYS)
    rows = (await db.execute(
        select(Review.id, Review.user_id)
        .where(Review.is_deleted.is_(False), Review.date_created >= window,
               Review.repost_of_id.is_(None))
        .order_by(Review.popularity_score.desc())
        .limit(1000)
    )).all()
    per_author: dict[int, int] = defaultdict(int)
    out: list[int] = []
    for rid, author in rows:
        if per_author[author] >= 3:
            continue
        per_author[author] += 1
        out.append(rid)
        if len(out) >= settings.FEED_GLOBAL_MAX:
            break
    return out


async def naive_collect_candidates(db: AsyncSession, user_id: int) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    out += [(i, fs.IN_NETWORK) for i in await naive_in_network(db, user_id)]
    out += [(i, fs.AFFINITY_AUTHORED) for i in await fs._affinity_authored(db, user_id)]
    out += [(i, fs.NETWORK_LIKES) for i in await naive_network_likes(db, user_id)]
    out += [(i, fs.DISCOVERY) for i in await naive_discovery(db, user_id)]
    out += [(i, fs.GLOBAL) for i in await naive_global(db, user_id)]
    return out


async def naive_generate(db: AsyncSession, user_id: int) -> list[fs.Candidate]:
    """Full naive feed: collect (pure SQL) -> hydrate -> dedup -> filter -> rank -> diversify.
    Mirrors feed.generate_feed exactly, minus the Redis seen-set and the final store."""
    raw = await naive_collect_candidates(db, user_id)

    row_ids = {rid for rid, _ in raw}
    rows = {r.id: r for r in (await db.execute(
        select(Review).where(Review.id.in_(row_ids))
    )).scalars().all()}
    repost_targets = {r.repost_of_id for r in rows.values() if r.repost_of_id is not None}
    originals = dict(rows)
    missing = repost_targets - originals.keys()
    if missing:
        originals.update({o.id: o for o in (await db.execute(
            select(Review).where(Review.id.in_(missing))
        )).scalars().all()})

    candidates = fs.dedup_candidates(raw, rows, originals)
    blocked, muted = await fs._blocked_and_muted(db, user_id)
    already_seen: set[str] = set()  # naive has no seen cache
    filtered = [c for c in candidates
                if fs.passes_hard_filters(c, blocked, muted, already_seen, user_id)]

    author_ids = {c.author_id for c in filtered}
    now = datetime.now(timezone.utc)
    affinity = {
        ub: decayed_score(sc, ua, now) for ub, sc, ua in (await db.execute(
            select(UserAffinity.user_b, UserAffinity.score, UserAffinity.updated_at).where(
                UserAffinity.user_a == user_id, UserAffinity.user_b.in_(author_ids or {-1})
            )
        )).all()
    }

    def score(c: fs.Candidate) -> float:
        hours_old = (now - c.row.date_created).total_seconds() / 3600
        boost = settings.FEED_CONTENT_BOOST if (
            c.source == fs.DISCOVERY and c.original.content_type is not None) else 1.0
        affinity_factor = affinity_multiplier(affinity.get(c.author_id, 0.0)) - 1.0
        return fs.rank_score(
            c.original.popularity_score, affinity_factor,
            fs._BUCKET_WEIGHT[c.source](), fs.recency(hours_old), boost,
        )

    filtered.sort(key=score, reverse=True)
    return await fs._diversify(db, filtered)
