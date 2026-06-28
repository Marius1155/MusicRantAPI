"""Feed benchmark harness: naive (pure SQL) vs warm (real app feed service + caches).

Measures full feed generation latency for a sample of users, at whatever scale is currently
seeded. Reports p50/p95/p99 + mean SQL round-trips per feed for both arms, and writes a JSON
result file so plot.py can draw the latency-vs-scale curves.

  python bench/benchmark.py --users-scale 100000 --sample 200
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from pathlib import Path

# point the app at the local throwaway stack BEFORE importing any app module
LOCAL_ASYNC = "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
os.environ.setdefault("DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("MIRROR_DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")

import numpy as np  # noqa: E402
from sqlalchemy import event, select, text  # noqa: E402

from app.core import feed_keys  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import async_session_factory, engine  # noqa: E402
from app.core.redis import redis  # noqa: E402
from app.models.social import Review  # noqa: E402
from app.services import feed as fs  # noqa: E402
import baseline  # noqa: E402

RESULTS = Path(__file__).parent / "results"

# ---- per-call SQL round-trip counter (engine-level) ----
_qcount = 0


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _count(conn, cursor, statement, params, context, executemany):
    global _qcount
    _qcount += 1


async def populate_global_hot(db):
    """Stand in for the 15-min Beat job: top recent posts by popularity into the global ZSET."""
    rows = (await db.execute(
        select(Review.id, Review.popularity_score)
        .where(Review.is_deleted.is_(False))
        .order_by(Review.popularity_score.desc())
        .limit(1000)
    )).all()
    await redis.delete(feed_keys.GLOBAL_HOT)
    if rows:
        await redis.zadd(feed_keys.GLOBAL_HOT, {str(rid): float(s) for rid, s in rows})


async def measure(coro_fn, *args):
    """Run coro_fn(*args), return (elapsed_ms, sql_queries, result)."""
    global _qcount
    _qcount = 0
    t0 = time.perf_counter()
    res = await coro_fn(*args)
    dt = (time.perf_counter() - t0) * 1000
    return dt, _qcount, res


def stats(samples: list[float]) -> dict:
    a = np.array(samples)
    return {
        "p50": float(np.percentile(a, 50)),
        "p95": float(np.percentile(a, 95)),
        "p99": float(np.percentile(a, 99)),
        "mean": float(a.mean()),
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users-scale", type=int, required=True, help="N users currently seeded (label)")
    ap.add_argument("--sample", type=int, default=200)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    settings_page = settings.FEED_PAGE_SIZE
    RESULTS.mkdir(exist_ok=True)

    async with async_session_factory() as db:
        n = await db.scalar(text("SELECT count(*) FROM users"))
    print(f"scale: {n:,} users seeded")
    sample_ids = rng.sample(range(1, n + 1), min(args.sample + args.warmup, n))

    # populate the global-hot set + pre-warm every sampled user's caches (one serve each =
    # the cold/rebuild cost, which is exactly the naive cost; warm steady-state is measured after)
    print("warming caches (global-hot + per-user fan-out/discovery)...")
    async with async_session_factory() as db:
        await populate_global_hot(db)
    for uid in sample_ids:
        async with async_session_factory() as db:
            await fs.serve(db, uid, 0, True)

    naive_ms, naive_q, warm_ms, warm_q, overlaps = [], [], [], [], []
    print(f"measuring {len(sample_ids)} users ({args.warmup} warmup, discarded)...")
    for i, uid in enumerate(sample_ids):
        # naive: pure SQL, no Redis, fresh session each call
        async with async_session_factory() as db:
            dt, q, cands = await measure(baseline.naive_generate, db, uid)
        if i >= args.warmup:
            naive_ms.append(dt); naive_q.append(q)

        # warm: real feed service, caches hot; clear seen+feed so it regenerates fully
        await redis.delete(feed_keys.seen(uid), feed_keys.current_feed(uid))
        async with async_session_factory() as db:
            dt, q, _ = await measure(fs.generate_feed, db, uid)
        if i >= args.warmup:
            warm_ms.append(dt); warm_q.append(q)
            # fairness: do the two arms produce the same feed? (no reposts seeded -> row==original)
            naive_top = {c.row.id for c in cands[:settings_page]}
            warm_top = {int(x) for x in await redis.lrange(feed_keys.current_feed(uid), 0, settings_page - 1)}
            if naive_top or warm_top:
                overlaps.append(len(naive_top & warm_top) / max(len(naive_top | warm_top), 1))

    result = {
        "scale": n,
        "sample": len(naive_ms),
        "naive": {**stats(naive_ms), "q_mean": float(np.mean(naive_q))},
        "warm": {**stats(warm_ms), "q_mean": float(np.mean(warm_q))},
    }
    result["speedup_p50"] = result["naive"]["p50"] / result["warm"]["p50"]
    result["speedup_p95"] = result["naive"]["p95"] / result["warm"]["p95"]
    result["feed_overlap"] = float(np.mean(overlaps)) if overlaps else 0.0

    out = RESULTS / f"scale_{n}.json"
    out.write_text(json.dumps(result, indent=2))

    print("\n" + "=" * 62)
    print(f"  RESULTS @ {n:,} users  (sample={result['sample']})")
    print("=" * 62)
    print(f"  {'':12} {'p50':>9} {'p95':>9} {'p99':>9} {'queries':>9}")
    for arm in ("naive", "warm"):
        r = result[arm]
        print(f"  {arm:12} {r['p50']:>8.1f}ms {r['p95']:>8.1f}ms {r['p99']:>8.1f}ms {r['q_mean']:>9.0f}")
    print("-" * 62)
    print(f"  speedup (p50): {result['speedup_p50']:>5.1f}x      (p95): {result['speedup_p95']:>5.1f}x")
    print(f"  feed overlap (naive vs warm, top-{settings_page}): {result['feed_overlap']*100:>4.0f}%")
    print(f"  written to {out}")
    await redis.aclose()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
