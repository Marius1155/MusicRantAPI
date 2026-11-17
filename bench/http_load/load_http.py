"""Closed-loop HTTP load against the local API (bench_api.py), one endpoint at a time.

For each (endpoint, concurrency): C workers send requests back to back for DURATION seconds
as random seeded users. Recorded: requests/s, latency percentiles, error count, and from
pg_stat_statements the Postgres time and number of SQL statements per request.

    python load_http.py [--only feed,profile_posts] [--duration 10] [--conc 1,8,32]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path

API = "/Users/mariusss/Coding/MusicRant/MusicRantAPI"
PG = "postgresql://bench:bench@localhost:5544/musicrant_bench"
os.environ.setdefault("DATABASE_URL", PG.replace("postgresql://", "postgresql+asyncpg://"))
os.environ.setdefault("MIRROR_DATABASE_URL", os.environ["DATABASE_URL"])
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")
os.environ["SECRET_KEY"] = "local-loadtest-only-" + "x" * 40
assert not os.path.exists(".env")
sys.path.insert(0, API)

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import numpy as np  # noqa: E402

from app.core.security import create_access_token  # noqa: E402

BASE = "http://127.0.0.1:8099"
OUT = Path(__file__).parent / "results.json"


class Pool:
    """Ids the scenarios draw from, read once from the seeded database."""

    def __init__(self):
        self.users: list[int] = []
        self.tokens: dict[int, str] = {}
        self.posts: list[int] = []
        self.busy_posts: list[int] = []
        self.projects: list[int] = []
        self.busy_users: list[int] = []

    async def load(self, n_users: int, rng: random.Random):
        c = await asyncpg.connect(PG)
        total = await c.fetchval("SELECT max(id) FROM users")
        self.users = rng.sample(range(1, total + 1), n_users)
        self.tokens = {u: create_access_token(u) for u in self.users}
        top = await c.fetchval("SELECT max(id) FROM reviews")
        ids = rng.sample(range(1, top + 1), 4000)
        self.posts = [r["id"] for r in await c.fetch(
            "SELECT id FROM reviews WHERE id = ANY($1::bigint[]) AND is_deleted = false", ids)]
        self.busy_posts = [r["id"] for r in await c.fetch(
            "SELECT id FROM reviews WHERE is_deleted = false ORDER BY comments_count DESC LIMIT 300")]
        self.projects = [r["object_id"] for r in await c.fetch(
            "SELECT object_id FROM reviews WHERE content_type = 'projects' AND id = ANY($1::bigint[])", ids)]
        self.busy_users = [r["user_id"] for r in await c.fetch(
            "SELECT user_id FROM reviews WHERE id = ANY($1::bigint[])", ids)]
        await c.close()
        print(f"pool: {len(self.users)} users, {len(self.posts)} posts, {len(self.busy_posts)} busy posts, "
              f"{len(self.projects)} reviewed projects")


def scenarios(p: Pool, rng: random.Random):
    r = rng.choice
    return {
        # name: (method, path builder, body builder)
        "feed_page1": ("GET", lambda: "/feed?cursor=0&refresh=false", None),
        "feed_rebuild": ("GET", lambda: "/feed?cursor=0&refresh=true", None),
        "feed_following": ("GET", lambda: "/feed/following?limit=20", None),
        "profile": ("GET", lambda: f"/users/{r(p.busy_users)}", None),
        "profile_posts": ("GET", lambda: f"/users/{r(p.busy_users)}/posts?limit=20", None),
        "post": ("GET", lambda: f"/reviews/{r(p.posts)}", None),
        "post_replies": ("GET", lambda: f"/reviews/{r(p.busy_posts)}/replies?sort=top&cursor=0&limit=20", None),
        "project_reviews": ("GET", lambda: f"/objects/projects/{r(p.projects)}/reviews?sort=popular&cursor=0", None),
        "project_detail": ("GET", lambda: f"/projects/{r(p.projects)}", None),
        "notifications": ("GET", lambda: "/notifications?offset=0&limit=30", None),
        "followers": ("GET", lambda: f"/users/{r(p.busy_users)}/followers?limit=30", None),
        "browse": ("GET", lambda: "/browse", None),
        "search_users": ("GET", lambda: f"/search/users?q={r(['an', 'mar', 'jo', 'sam', 'user1', 'al'])}&limit=20", None),
        "like": ("POST", lambda: f"/reviews/{r(p.posts)}/like", None),
        "create_post": ("POST", lambda: "/posts", lambda: {"text": f"load test post {rng.random():.6f}"}),
        "follow": ("POST", lambda: f"/users/{r(p.busy_users)}/follow", None),
    }


async def window(name, spec, pool: Pool, C: int, duration: float, rng: random.Random) -> dict:
    method, path, body = spec
    c = await asyncpg.connect(PG)
    await c.execute("SELECT pg_stat_statements_reset()")
    await c.close()

    lat: list[float] = []
    codes: dict[int, int] = {}
    fails = 0
    deadline = time.perf_counter() + duration
    limits = httpx.Limits(max_connections=C + 4, max_keepalive_connections=C + 4)
    async with httpx.AsyncClient(base_url=BASE, timeout=60.0, limits=limits) as client:
        async def worker():
            nonlocal fails
            while time.perf_counter() < deadline:
                uid = rng.choice(pool.users)
                t0 = time.perf_counter()
                try:
                    resp = await client.request(
                        method, path(), json=body() if body else None,
                        headers={"Authorization": f"Bearer {pool.tokens[uid]}"})
                    codes[resp.status_code] = codes.get(resp.status_code, 0) + 1
                except Exception:
                    fails += 1
                    continue
                lat.append((time.perf_counter() - t0) * 1000)

        t = time.perf_counter()
        await asyncio.gather(*[worker() for _ in range(C)])
        elapsed = time.perf_counter() - t

    c = await asyncpg.connect(PG)
    row = await c.fetchrow(
        "SELECT coalesce(sum(total_exec_time), 0) AS ms, coalesce(sum(calls), 0) AS calls "
        "FROM pg_stat_statements WHERE query NOT ILIKE '%pg_stat_statements%'")
    await c.close()
    done = len(lat)
    a = np.array(lat) if lat else np.array([float("nan")])
    ok = sum(n for code, n in codes.items() if code < 400)
    return {
        "endpoint": name, "C": C, "rps": done / elapsed, "ok": ok,
        "p50": float(np.percentile(a, 50)), "p95": float(np.percentile(a, 95)), "p99": float(np.percentile(a, 99)),
        "codes": {str(k): v for k, v in sorted(codes.items())}, "transport_errors": fails,
        "db_ms_per_req": float(row["ms"]) / max(done, 1), "sql_per_req": float(row["calls"]) / max(done, 1),
    }


async def top_queries(n=3):
    c = await asyncpg.connect(PG)
    rows = await c.fetch(
        "SELECT left(regexp_replace(query, '\\s+', ' ', 'g'), 160) AS q, calls, round(total_exec_time::numeric, 1) AS ms "
        "FROM pg_stat_statements WHERE query NOT ILIKE '%pg_stat_statements%' ORDER BY total_exec_time DESC LIMIT $1", n)
    await c.close()
    return [dict(r) | {"ms": float(r["ms"])} for r in rows]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--duration", type=float, default=10.0)
    ap.add_argument("--conc", default="1,8,32")
    ap.add_argument("--users", type=int, default=400)
    args = ap.parse_args()
    rng = random.Random(11)
    pool = Pool()
    await pool.load(args.users, rng)
    specs = scenarios(pool, rng)
    names = [n for n in args.only.split(",") if n] or list(specs)
    results = json.loads(OUT.read_text()) if OUT.exists() else []
    for name in names:
        for C in [int(x) for x in args.conc.split(",")]:
            res = await window(name, specs[name], pool, C, args.duration, rng)
            res["top_sql"] = await top_queries()
            results = [x for x in results if not (x["endpoint"] == name and x["C"] == C)] + [res]
            OUT.write_text(json.dumps(results, indent=1))
            print(f"{name:16} C={C:>3} {res['rps']:>7.1f} req/s  p50 {res['p50']:>7.1f}  p95 {res['p95']:>8.1f}  "
                  f"p99 {res['p99']:>8.1f} ms | sql/req {res['sql_per_req']:>6.1f}  db {res['db_ms_per_req']:>7.1f} ms/req | "
                  f"{res['codes']} err {res['transport_errors']}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
