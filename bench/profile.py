"""Per-stage profiling harness: where does each arm spend its time, at the current scale?

  python bench/profile.py --users-scale 1000000 --sample 150

Writes results/stages_{scale}.json (median ms + median SQL round-trips per stage, both arms)
and prints a side-by-side table. plot.py turns these into the stacked-bar figure.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
from pathlib import Path

LOCAL_ASYNC = "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
os.environ.setdefault("DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("MIRROR_DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")

import numpy as np  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from app.core import feed_keys  # noqa: E402
from app.core.database import async_session_factory, engine  # noqa: E402
from app.core.redis import redis  # noqa: E402
from app.models.social import Review  # noqa: E402
from app.services import feed as fs  # noqa: E402
import staged  # noqa: E402

RESULTS = Path(__file__).parent / "results"


async def populate_global_hot(db):
    rows = (await db.execute(
        select(Review.id, Review.popularity_score)
        .where(Review.is_deleted.is_(False))
        .order_by(Review.popularity_score.desc()).limit(1000)
    )).all()
    await redis.delete(feed_keys.GLOBAL_HOT)
    if rows:
        await redis.zadd(feed_keys.GLOBAL_HOT, {str(rid): float(s) for rid, s in rows})


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users-scale", type=int, required=True)
    ap.add_argument("--sample", type=int, default=150)
    ap.add_argument("--warmup", type=int, default=15)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    RESULTS.mkdir(exist_ok=True)

    async with async_session_factory() as db:
        n = await db.scalar(text("SELECT count(*) FROM users"))
    print(f"scale: {n:,} users")
    sample_ids = rng.sample(range(1, n + 1), min(args.sample + args.warmup, n))

    print("warming caches...")
    async with async_session_factory() as db:
        await populate_global_hot(db)
    for uid in sample_ids:
        async with async_session_factory() as db:
            await fs.serve(db, uid, 0, True)

    # collect per-stage samples
    acc = {arm: {s: [] for s in staged.STAGES} for arm in ("naive", "warm")}
    accq = {arm: {s: [] for s in staged.STAGES} for arm in ("naive", "warm")}
    print(f"profiling {len(sample_ids)} users ({args.warmup} warmup)...")
    for i, uid in enumerate(sample_ids):
        async with async_session_factory() as db:
            pn, _ = await staged.staged_naive(db, uid)
        await redis.delete(feed_keys.seen(uid), feed_keys.current_feed(uid))
        async with async_session_factory() as db:
            pw, _ = await staged.staged_warm(db, uid)
        if i < args.warmup:
            continue
        for s in staged.STAGES:
            acc["naive"][s].append(pn.t[s]); accq["naive"][s].append(pn.q[s])
            acc["warm"][s].append(pw.t[s]); accq["warm"][s].append(pw.q[s])

    def med(d):
        return {s: float(np.median(v)) for s, v in d.items()}

    result = {
        "scale": n,
        "naive": med(acc["naive"]), "naive_q": med(accq["naive"]),
        "warm": med(acc["warm"]), "warm_q": med(accq["warm"]),
    }
    (RESULTS / f"stages_{n}.json").write_text(json.dumps(result, indent=2))

    print("\n" + "=" * 74)
    print(f"  STAGE BREAKDOWN @ {n:,} users   (median ms | median SQL queries)")
    print("=" * 74)
    print(f"  {'stage':18} {'naive ms':>10} {'naive q':>8}   {'warm ms':>10} {'warm q':>8}")
    print("  " + "-" * 70)
    for s in staged.STAGES:
        print(f"  {s:18} {result['naive'][s]:>9.1f} {result['naive_q'][s]:>8.0f}   "
              f"{result['warm'][s]:>9.1f} {result['warm_q'][s]:>8.0f}")
    print("  " + "-" * 70)
    print(f"  {'TOTAL':18} {sum(result['naive'].values()):>9.1f} {sum(result['naive_q'].values()):>8.0f}   "
          f"{sum(result['warm'].values()):>9.1f} {sum(result['warm_q'].values()):>8.0f}")
    print(f"\n  written to {RESULTS / f'stages_{n}.json'}")
    await redis.aclose()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
