"""Per-stage profiling of both feed arms.

Runs the SAME pipelines as baseline.naive_generate / feed.generate_feed, but with a timer +
SQL-round-trip counter around each stage, so we can see WHERE the time goes. in_network is
split into primary/celebrity and discovery into seed/similar/hotreviews — the sub-stages where
the naive arm is hypothesised to spend its time (live Jaccard + per-artist hot-review fan-out).

Stages are timed by calling the identical underlying readers (warm: feed-service + Redis;
naive: baseline.* live SQL), and the post-collection stages (hydrate/filter/rank/diversify)
are shared code, so the two arms differ only in candidate collection.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import perf_counter

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import feed_keys
from app.core.config import settings
from app.core.database import engine
from app.core.redis import redis
from app.models.artist import ArtistSimilarity
from app.models.feed import UserAffinity
from app.models.social import Review
from app.services import feed as fs
from app.services.affinity import affinity_multiplier, decayed_score
import baseline

STAGES = [
    "in_primary", "in_celebrity", "affinity_authored", "network_likes",
    "disc_seed", "disc_similar", "disc_hotreviews", "global",
    "hydrate", "filter", "rank", "diversify",
]

_qcount = 0


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _count(conn, cursor, statement, params, context, executemany):
    global _qcount
    _qcount += 1


class Prof:
    def __init__(self):
        self.t: dict[str, float] = {}
        self.q: dict[str, int] = {}


@asynccontextmanager
async def stage(prof: Prof, name: str):
    global _qcount
    q0, t0 = _qcount, perf_counter()
    try:
        yield
    finally:
        prof.t[name] = (perf_counter() - t0) * 1000
        prof.q[name] = _qcount - q0


# warm bucket readers that hit the caches (replicate the feed service's Redis paths so the
# primary/network_likes/similar/hotreviews sub-stages can be timed individually)

async def _warm_primary(db, uid):
    key = feed_keys.primary(uid)
    ids = [int(i) for i in await redis.zrevrange(key, 0, settings.FEED_IN_NETWORK_MAX - 1)]
    if ids:
        await redis.expire(key, settings.FEED_FANOUT_TTL_SEC)
        return ids
    return await fs._rebuild_primary(db, uid)


async def _warm_network_likes(db, uid):
    key = feed_keys.network_likes(uid)
    ids = [int(i) for i in await redis.zrevrange(key, 0, settings.FEED_NETWORK_LIKES_MAX - 1)]
    if ids:
        await redis.expire(key, settings.FEED_FANOUT_TTL_SEC)
        return ids
    return await fs._rebuild_network_likes(db, uid)


async def _warm_similar(db, seeds):
    if not seeds:
        return []
    sim_rows = (await db.execute(
        select(ArtistSimilarity.artist_id, ArtistSimilarity.other_artist_id, ArtistSimilarity.score)
        .where(ArtistSimilarity.artist_id.in_(seeds))
        .order_by(ArtistSimilarity.artist_id, ArtistSimilarity.score.desc())
    )).all()
    per_seed: dict[int, int] = defaultdict(int)
    similar: list[int] = []
    for seed, other, _ in sim_rows:
        if per_seed[seed] < settings.FEED_DISCOVERY_SIMILAR_PER_ARTIST:
            per_seed[seed] += 1
            similar.append(other)
    return list(dict.fromkeys(similar))


async def _warm_hot_reviews(db, similar):
    ids: list[int] = []
    seen: set[int] = set()
    for aid in similar:
        for rid in await fs.hot_reviews_for_artist(db, aid):
            if rid not in seen:
                seen.add(rid)
                ids.append(rid)
    return ids


def _assemble(in_net, aa, nl, disc, gl):
    return ([(i, fs.IN_NETWORK) for i in in_net]
            + [(i, fs.AFFINITY_AUTHORED) for i in aa]
            + [(i, fs.NETWORK_LIKES) for i in nl]
            + [(i, fs.DISCOVERY) for i in disc]
            + [(i, fs.GLOBAL) for i in gl])


async def _finish(db: AsyncSession, uid: int, raw, prof: Prof) -> list[int]:
    """Hydrate -> filter -> rank -> diversify (identical code for both arms)."""
    async with stage(prof, "hydrate"):
        row_ids = {rid for rid, _ in raw}
        rows = {r.id: r for r in (await db.execute(
            select(Review).where(Review.id.in_(row_ids)))).scalars().all()}
        repost_targets = {r.repost_of_id for r in rows.values() if r.repost_of_id is not None}
        originals = dict(rows)
        missing = repost_targets - originals.keys()
        if missing:
            originals.update({o.id: o for o in (await db.execute(
                select(Review).where(Review.id.in_(missing)))).scalars().all()})

    async with stage(prof, "filter"):
        candidates = fs.dedup_candidates(raw, rows, originals)
        blocked, muted = await fs._blocked_and_muted(db, uid)
        filtered = [c for c in candidates
                    if fs.passes_hard_filters(c, blocked, muted, set(), uid)]

    async with stage(prof, "rank"):
        author_ids = {c.author_id for c in filtered}
        now = datetime.now(timezone.utc)
        affinity = {ub: decayed_score(sc, ua, now) for ub, sc, ua in (await db.execute(
            select(UserAffinity.user_b, UserAffinity.score, UserAffinity.updated_at).where(
                UserAffinity.user_a == uid, UserAffinity.user_b.in_(author_ids or {-1})))).all()}

        def score(c):
            hours_old = (now - c.row.date_created).total_seconds() / 3600
            boost = settings.FEED_CONTENT_BOOST if (
                c.source == fs.DISCOVERY and c.original.content_type is not None) else 1.0
            af = affinity_multiplier(affinity.get(c.author_id, 0.0)) - 1.0
            return fs.rank_score(c.original.popularity_score, af,
                                 fs._BUCKET_WEIGHT[c.source](), fs.recency(hours_old), boost)
        filtered.sort(key=score, reverse=True)

    async with stage(prof, "diversify"):
        final = await fs._diversify(db, filtered)
    return [c.row.id for c in final]


async def staged_warm(db: AsyncSession, uid: int) -> tuple[Prof, list[int]]:
    prof = Prof()
    async with stage(prof, "in_primary"):
        prim = await _warm_primary(db, uid)
    async with stage(prof, "in_celebrity"):
        celeb = await fs._celebrity_posts(db, uid)
    in_net = list(dict.fromkeys(prim + celeb))
    async with stage(prof, "affinity_authored"):
        aa = list(await fs._affinity_authored(db, uid))
    async with stage(prof, "network_likes"):
        nl = await _warm_network_likes(db, uid)
    async with stage(prof, "disc_seed"):
        seeds = await baseline.naive_top_artists(db, uid)
    async with stage(prof, "disc_similar"):
        similar = await _warm_similar(db, seeds)
    async with stage(prof, "disc_hotreviews"):
        disc = await _warm_hot_reviews(db, similar)
    async with stage(prof, "global"):
        gl = await fs._global_viral()
    feed = await _finish(db, uid, _assemble(in_net, aa, nl, disc, gl), prof)
    return prof, feed


async def staged_naive(db: AsyncSession, uid: int) -> tuple[Prof, list[int]]:
    prof = Prof()
    async with stage(prof, "in_primary"):
        prim = await baseline.naive_in_primary(db, uid)
    async with stage(prof, "in_celebrity"):
        celeb = await fs._celebrity_posts(db, uid)
    in_net = list(dict.fromkeys(prim + celeb))
    async with stage(prof, "affinity_authored"):
        aa = list(await fs._affinity_authored(db, uid))
    async with stage(prof, "network_likes"):
        nl = await baseline.naive_network_likes(db, uid)
    async with stage(prof, "disc_seed"):
        seeds = await baseline.naive_top_artists(db, uid)
    async with stage(prof, "disc_similar"):
        similar = await baseline.naive_similar_artists(db, seeds)
    async with stage(prof, "disc_hotreviews"):
        disc = await baseline.naive_hot_reviews(db, similar)
    async with stage(prof, "global"):
        gl = await baseline.naive_global(db, uid)
    feed = await _finish(db, uid, _assemble(in_net, aa, nl, disc, gl), prof)
    return prof, feed
