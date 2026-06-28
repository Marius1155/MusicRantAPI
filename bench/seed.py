#!/usr/bin/env python3
"""Synthetic social-graph generator for the feed benchmark.

Builds, on top of the real catalog subset, a realistic-shape social layer:
  - users
  - a power-law follow graph (preferential attachment -> a few celebrities)
  - posts + reviews with heavy-tailed interaction counts (the Reddit-hot popularity
    is computed exactly like app.services.popularity)
  - real review_likes rows (drive the network-likes bucket + user affinity)
  - the derived structures the feed reads: review_artists, artist_affinity,
    user_affinity, and the precomputed artist_similarity (the weekly-job output the
    WARM arm relies on; the NAIVE arm recomputes its equivalent live).

Everything is generated vectorized with numpy, written to CSV, and bulk-loaded with
COPY. Deterministic for a given --seed. Scale is set by --users; all other volumes
derive from it.

  python bench/seed.py --users 10000 --clear
"""
from __future__ import annotations

import argparse
import asyncio
import math
import time
from pathlib import Path

import asyncpg
import numpy as np
import pandas as pd

LOCAL_DSN = "postgresql://bench:bench@localhost:5544/musicrant_bench"
DATA = Path(__file__).parent / "data"

# per-user volume knobs (means of skewed distributions)
AVG_FOLLOWS = 30.0
AVG_POSTS = 8.0
REVIEW_FRAC = 0.6          # share of posts that are reviews (carry content_type+object_id+stars)
PROJECT_REVIEW_FRAC = 0.5  # within reviews, projects vs songs
# Reddit-hot constants (must match app.services.popularity)
EPOCH = 1134028003
SCALE = 45000.0
W_LIKE, W_REPOST, W_COMMENT = 1.0, 3.0, 4.0

# synth tables to truncate on --clear. NOT users: the catalog's added_by_id FK-refs
# users, so TRUNCATE ... CASCADE from users would wipe the catalog. users is cleared
# with DELETE instead (safe — every catalog added_by_id is null).
SYNTH_TABLES = [
    "artist_similarity", "user_affinity", "artist_affinity", "review_artists",
    "review_likes", "reviews", "user_follows",
]


def log(msg: str, t0: float | None = None) -> float:
    now = time.time()
    if t0 is not None:
        print(f"  {msg} ({now - t0:.1f}s)", flush=True)
    else:
        print(msg, flush=True)
    return now


def lognormal_counts(rng, n: int, mean: float, sigma: float = 1.0) -> np.ndarray:
    """n non-negative integer draws whose mean is ~`mean`, heavy right tail."""
    mu = math.log(mean) - 0.5 * sigma * sigma
    return np.rint(rng.lognormal(mu, sigma, n)).astype(np.int64)


async def copy_csv(conn, table: str, df: pd.DataFrame):
    # \N sentinel for NULLs so real empty strings ("") stay empty, not NULL
    path = DATA / f"seed_{table}.csv"
    df.to_csv(path, index=False, header=True, na_rep="\\N")
    with open(path, "rb") as f:
        await conn.copy_to_table(
            table, source=f, columns=list(df.columns),
            format="csv", header=True, null="\\N",
        )
    path.unlink()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, required=True)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--clear", action="store_true", help="truncate synthetic tables first")
    args = ap.parse_args()

    N = args.users
    rng = np.random.default_rng(args.seed)
    DATA.mkdir(exist_ok=True)
    conn = await asyncpg.connect(LOCAL_DSN)
    overall = time.time()

    try:
        if args.clear:
            t = log(f"clearing synthetic tables")
            # replica role skips FK RI triggers: DELETE FROM users otherwise fires a per-row
            # catalog FK re-check (added_by_id), which was ~39min at 1M.
            await conn.execute("SET session_replication_role = replica")
            await conn.execute(
                "TRUNCATE %s RESTART IDENTITY CASCADE" % ", ".join(SYNTH_TABLES))
            await conn.execute("DELETE FROM users")
            await conn.execute("ALTER SEQUENCE users_id_seq RESTART WITH 1")
            await conn.execute("SET session_replication_role = origin")
            log("cleared", t)

        # real catalog ids to point reviews at
        t = log("loading catalog ids")
        proj_ids = np.array([r[0] for r in await conn.fetch("SELECT id FROM projects")], dtype=np.int64)
        song_ids = np.array([r[0] for r in await conn.fetch("SELECT id FROM songs")], dtype=np.int64)
        log(f"catalog: {len(proj_ids):,} projects, {len(song_ids):,} songs", t)

        # ---- users (ids will be 1..N, contiguous) ----
        t = log(f"users: {N:,}")
        users = pd.DataFrame({
            "email": [f"u{i}@bench.local" for i in range(N)],
            "username": [f"user{i}" for i in range(N)],
            "is_active": True, "is_verified": True, "bio": "", "pronouns": "",
            "subscription_tier": "FREE", "reviews_count": 0,
        })
        await copy_csv(conn, "users", users)
        log("users loaded", t)

        # ---- follow graph: preferential attachment -> power-law followers ----
        t = log("follow graph")
        k = np.clip(lognormal_counts(rng, N, AVG_FOLLOWS), 0, N - 1)
        E = int(k.sum())
        src = np.repeat(np.arange(N, dtype=np.int64), k)
        attract = rng.pareto(1.2, N) + 1.0           # heavy-tailed attractiveness
        p = attract / attract.sum()
        tgt = rng.choice(N, size=E, p=p)
        mask = src != tgt
        src, tgt = src[mask], tgt[mask]
        key = np.unique(src * np.int64(N) + tgt)      # dedup (follower, followed)
        src, tgt = key // N, key % N
        follows = pd.DataFrame({"follower_id": src + 1, "followed_id": tgt + 1})
        await copy_csv(conn, "user_follows", follows)
        log(f"{len(follows):,} follow edges", t)

        t = log("follower/following counts")
        await conn.execute("""
            UPDATE users u SET following_count = c.cnt
            FROM (SELECT follower_id id, count(*) cnt FROM user_follows GROUP BY 1) c WHERE u.id=c.id;
        """)
        await conn.execute("""
            UPDATE users u SET followers_count = c.cnt
            FROM (SELECT followed_id id, count(*) cnt FROM user_follows GROUP BY 1) c WHERE u.id=c.id;
        """)
        mx = await conn.fetchval("SELECT max(followers_count) FROM users")
        nceleb = await conn.fetchval("SELECT count(*) FROM users WHERE followers_count >= 10000")
        log(f"max followers={mx:,}, celebrities(>=10k)={nceleb}", t)

        # ---- posts/reviews (ids 1..M) ----
        t = log("posts/reviews")
        pc = np.clip(lognormal_counts(rng, N, AVG_POSTS), 0, None)
        author = np.repeat(np.arange(N, dtype=np.int64), pc) + 1
        M = len(author)
        is_review = rng.random(M) < REVIEW_FRAC
        is_proj = is_review & (rng.random(M) < PROJECT_REVIEW_FRAC)
        is_song = is_review & ~is_proj  # any review that isn't a project is a song
        content_type = np.where(is_proj, "projects", np.where(is_song, "songs", None))
        object_id = np.full(M, -1, dtype=np.int64)
        object_id[is_proj] = proj_ids[rng.integers(0, len(proj_ids), is_proj.sum())]
        object_id[is_song] = song_ids[rng.integers(0, len(song_ids), is_song.sum())]
        stars = np.where(is_review, rng.integers(1, 11, M) * 0.5, np.nan)  # 0.5..5.0

        # ages: most within the 30d feed windows, tail out to 45d
        age_days = np.clip(rng.exponential(12.0, M), 0, 45)
        now = pd.Timestamp.now("UTC").tz_localize(None)
        created = now - pd.to_timedelta(age_days, unit="D")

        # heavy-tailed interaction counts
        target_likes = np.floor(rng.pareto(1.8, M) * 2.5).astype(np.int64)
        comments = np.floor(rng.pareto(2.5, M) * 1.2).astype(np.int64)
        reposts = np.floor(rng.pareto(3.0, M) * 0.8).astype(np.int64)

        # real like rows, then dedup -> actual like counts (keeps popularity consistent)
        like_rev = np.repeat(np.arange(M, dtype=np.int64), target_likes)
        like_usr = rng.integers(0, N, len(like_rev))
        lkey = np.unique(like_usr * np.int64(M) + like_rev)
        like_usr, like_rev = lkey // M, lkey % M
        likes = np.bincount(like_rev, minlength=M).astype(np.int64)

        wi = W_LIKE * likes + W_REPOST * reposts + W_COMMENT * comments
        created_secs = created.asi8 / 1e9  # ns since epoch -> seconds
        pop = np.log10(np.maximum(wi, 1.0)) + (created_secs - EPOCH) / SCALE

        reviews = pd.DataFrame({
            "user_id": author,
            "content_type": pd.array(content_type, dtype="string"),
            "object_id": pd.array(np.where(object_id < 0, pd.NA, object_id), dtype="Int64"),
            "stars": pd.array(np.where(is_review, stars, pd.NA), dtype="Float64"),
            "text": "synthetic post",
            "date_created": created, "date_updated": created,
            "likes_count": likes, "comments_count": comments,
            "reposts_count": reposts, "dislikes_count": 0,
            "popularity_score": pop, "is_latest": True,
        })
        await copy_csv(conn, "reviews", reviews)
        log(f"{M:,} posts ({int(is_review.sum()):,} reviews)", t)

        t = log("review_likes")
        rl = pd.DataFrame({"user_id": like_usr + 1, "review_id": like_rev + 1})
        await copy_csv(conn, "review_likes", rl)
        log(f"{len(rl):,} likes", t)

        # ---- derived structures (mirror what the app precomputes) ----
        t = log("review_artists (flatten reviews -> artists)")
        await conn.execute("""
            INSERT INTO review_artists (review_id, artist_id)
            SELECT r.id, pa.artist_id FROM reviews r
              JOIN project_artists pa ON pa.project_id = r.object_id
             WHERE r.content_type = 'projects'
            UNION
            SELECT r.id, sa.artist_id FROM reviews r
              JOIN song_artists sa ON sa.song_id = r.object_id
             WHERE r.content_type = 'songs'
            ON CONFLICT DO NOTHING;
        """)
        log(f"{await conn.fetchval('SELECT count(*) FROM review_artists'):,} rows", t)

        t = log("artist_affinity (user -> artist)")
        await conn.execute("""
            INSERT INTO artist_affinity (user_id, artist_id, score, review_count, last_reviewed_at, updated_at)
            SELECT r.user_id, ra.artist_id, ln(1 + count(*))::float, count(*),
                   max(r.date_created), now()
            FROM reviews r JOIN review_artists ra ON ra.review_id = r.id
            GROUP BY r.user_id, ra.artist_id;
        """)
        log(f"{await conn.fetchval('SELECT count(*) FROM artist_affinity'):,} rows", t)

        t = log("user_affinity (top-40 per user, from likes)")
        await conn.execute("""
            INSERT INTO user_affinity (user_a, user_b, score, updated_at)
            SELECT user_a, user_b, score, now() FROM (
              SELECT l.user_id AS user_a, r.user_id AS user_b, count(*)::float AS score,
                     row_number() OVER (PARTITION BY l.user_id ORDER BY count(*) DESC) rn
              FROM review_likes l JOIN reviews r ON r.id = l.review_id
              WHERE l.user_id <> r.user_id
              GROUP BY l.user_id, r.user_id
            ) s WHERE rn <= 40;
        """)
        log(f"{await conn.fetchval('SELECT count(*) FROM user_affinity'):,} rows", t)

        t = log("artist_similarity (Jaccard top-5 per artist — the weekly-job output)")
        await conn.execute("""
            INSERT INTO artist_similarity (artist_id, other_artist_id, score)
            WITH fans AS (
              SELECT artist_id, count(*) c FROM artist_affinity GROUP BY artist_id
            ),
            pairs AS (
              SELECT a1.artist_id a, a2.artist_id b, count(*) shared
              FROM artist_affinity a1 JOIN artist_affinity a2
                ON a1.user_id = a2.user_id AND a1.artist_id <> a2.artist_id
              GROUP BY a1.artist_id, a2.artist_id
            ),
            j AS (
              SELECT p.a, p.b, p.shared::float / (fa.c + fb.c - p.shared) score,
                     row_number() OVER (PARTITION BY p.a
                       ORDER BY p.shared::float / (fa.c + fb.c - p.shared) DESC) rn
              FROM pairs p JOIN fans fa ON fa.artist_id = p.a JOIN fans fb ON fb.artist_id = p.b
            )
            SELECT a, b, score FROM j WHERE rn <= 5
            ON CONFLICT DO NOTHING;
        """)
        log(f"{await conn.fetchval('SELECT count(*) FROM artist_similarity'):,} rows", t)

        t = log("ANALYZE")
        await conn.execute("ANALYZE")
        log("analyzed", t)

        size = await conn.fetchval("SELECT pg_size_pretty(pg_database_size('musicrant_bench'))")
        log(f"\nDONE N={N:,} in {time.time()-overall:.1f}s | DB size now {size}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
