"""Concurrent-load / DB-strain test: the experiment where fan-out shines.

The single-request latency benchmark measures the read side of a write-time/read-time trade,
so it understates fan-out. Fan-out's real value is DB-load offload: an in-network read is a
Postgres follows-join in the naive arm but an O(1) Redis ZSET read with fan-out. Under
concurrency the join saturates DB CPU and the ZSET read doesn't touch the DB at all.

Closed-loop load: C concurrent workers hammer feeds for a fixed window, swept over C. For
each (workload, C) we record throughput, tail latency, and — via pg_stat_statements reset
around the window — the actual Postgres CPU-time consumed (the headline strain number).

Two experiments:
  isolated = just the fanned-out buckets (in_network + network_likes): naive SQL vs Redis
  full     = the whole feed: naive_generate vs the real generate_feed

  python bench/loadtest.py --users-scale 100000
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from pathlib import Path

LOCAL_ASYNC = "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
LOCAL_PG = "postgresql://bench:bench@localhost:5544/musicrant_bench"
os.environ.setdefault("DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("MIRROR_DATABASE_URL", LOCAL_ASYNC)
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")

import asyncpg  # noqa: E402
import numpy as np  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.core import feed_keys  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.redis import redis  # noqa: E402
from app.models.social import Review  # noqa: E402
from app.services import feed as fs  # noqa: E402
import baseline  # noqa: E402

RESULTS = Path(__file__).parent / "results"
DURATION = 8.0  # seconds per (workload, C) window
# per-experiment concurrency: the full naive feed runs concurrent Jaccard self-joins that
# OOM-crash Postgres past C=16 at 1M, so the heavy experiment is capped (it already shows
# total meltdown there); the cheap isolated experiment sweeps the full range.
CONCURRENCY = {"isolated": [1, 4, 8, 16, 32, 64], "full": [1, 4, 8, 16]}

# big pool so offered concurrency actually reaches the DB; statement_timeout caps a runaway
# query so a single melted-DB feed can't hang the whole window (counted as an error), and a
# modest work_mem keeps concurrent heavy queries from exhausting container RAM.
ENGINE = create_async_engine(
    LOCAL_ASYNC, pool_size=70, max_overflow=20,
    connect_args={"server_settings": {"statement_timeout": "60000", "work_mem": "32MB"}})
LS = async_sessionmaker(ENGINE, expire_on_commit=False)


# workloads -------------------------------------------------------------

async def naive_innet(db, uid):
    await baseline.naive_in_network(db, uid)
    await baseline.naive_network_likes(db, uid)


async def warm_innet(uid):
    await redis.zrevrange(feed_keys.primary(uid), 0, settings.FEED_IN_NETWORK_MAX - 1)
    await redis.zrevrange(feed_keys.network_likes(uid), 0, settings.FEED_NETWORK_LIKES_MAX - 1)


async def naive_full(db, uid):
    await baseline.naive_generate(db, uid)


async def warm_full(db, uid):
    await redis.delete(feed_keys.seen(uid), feed_keys.current_feed(uid))
    await fs.generate_feed(db, uid)


# load runner -----------------------------------------------------------

_DBSTAT = ("SELECT tup_returned, blks_read + blks_hit AS blks FROM pg_stat_database "
           "WHERE datname='musicrant_bench'")


async def run_window(workload, needs_db, sample, C) -> dict:
    """C closed-loop workers for DURATION sec. Returns throughput, latency, DB strain.
    Stat connections are opened fresh per snapshot (not held across the window) so a long,
    DB-melting window can't idle-drop them; and no monitoring query runs during the window,
    so pg_stat_statements captures only the workload's Postgres CPU-time."""
    c = await asyncpg.connect(LOCAL_PG)
    await c.execute("SELECT pg_stat_statements_reset()")
    db0 = await c.fetchrow(_DBSTAT)
    await c.close()

    lat: list[float] = []
    done = 0
    errors = 0
    deadline = time.perf_counter() + DURATION

    async def worker():
        nonlocal done, errors
        while time.perf_counter() < deadline:
            uid = random.choice(sample)
            t0 = time.perf_counter()
            try:
                if needs_db:
                    async with LS() as db:
                        await workload(db, uid)
                else:
                    await workload(uid)
            except Exception:  # statement_timeout / saturation under load = a real outcome
                errors += 1
                continue
            lat.append((time.perf_counter() - t0) * 1000)
            done += 1

    t_start = time.perf_counter()
    await asyncio.gather(*[worker() for _ in range(C)])
    elapsed = time.perf_counter() - t_start

    c = await asyncpg.connect(LOCAL_PG)
    db_cpu = await c.fetchval("SELECT coalesce(sum(total_exec_time), 0) FROM pg_stat_statements")
    db1 = await c.fetchrow(_DBSTAT)
    await c.close()
    a = np.array(lat) if lat else np.array([float("nan")])
    return {
        "C": C,
        "throughput": done / elapsed,
        "p50": float(np.percentile(a, 50)),
        "p95": float(np.percentile(a, 95)),
        "p99": float(np.percentile(a, 99)),
        "db_cpu_ms": float(db_cpu),
        "db_cpu_per_feed_ms": float(db_cpu) / max(done, 1),
        "db_tuples": db1["tup_returned"] - db0["tup_returned"],
        "completed": done,
        "errors": errors,
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users-scale", type=int, required=True)
    ap.add_argument("--pool", type=int, default=500, help="distinct users drawn from under load")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    RESULTS.mkdir(exist_ok=True)

    async with LS() as db:
        n = await db.scalar(text("SELECT count(*) FROM users"))
    print(f"scale: {n:,} users")
    sample = rng.sample(range(1, n + 1), min(args.pool, n))

    # pre-warm the caches the fan-out arm reads (global-hot + per-user primary/network_likes)
    print("warming caches...")
    async with LS() as db:
        rows = (await db.execute(
            select(Review.id, Review.popularity_score)
            .where(Review.is_deleted.is_(False))
            .order_by(Review.popularity_score.desc()).limit(1000))).all()
    await redis.delete(feed_keys.GLOBAL_HOT)
    if rows:
        await redis.zadd(feed_keys.GLOBAL_HOT, {str(r): float(s) for r, s in rows})
    for uid in sample:
        async with LS() as db:
            await fs.serve(db, uid, 0, True)

    workloads = {
        "isolated": [("naive", naive_innet, True), ("warm", warm_innet, False)],
        "full": [("naive", naive_full, True), ("warm", warm_full, True)],
    }
    result = {"scale": n, "duration": DURATION}
    out = RESULTS / f"load_{n}.json"
    for exp, arms in workloads.items():
        result[exp] = {}
        for arm, fn, needs_db in arms:
            series = []
            for C in CONCURRENCY[exp]:
                r = await run_window(fn, needs_db, sample, C)
                series.append(r)
                print(f"  {exp:9} {arm:5} C={C:>3}: "
                      f"{r['throughput']:>8.0f} feeds/s | p99 {r['p99']:>8.1f}ms | "
                      f"DB-CPU {r['db_cpu_per_feed_ms']:>7.2f}ms/feed ({r['db_cpu_ms']/1000:>5.1f}s total)"
                      f" | err {r['errors']}")
            result[exp][arm] = series
            out.write_text(json.dumps(result, indent=2))  # incremental save (survive a crash)

    print(f"\nwritten to {out}")
    await redis.aclose()
    await ENGINE.dispose()


if __name__ == "__main__":
    asyncio.run(main())
