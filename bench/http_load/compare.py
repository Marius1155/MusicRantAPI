"""Old post builder (one post at a time) vs the batched one: must produce identical output.

Step 1 creates posts of every shape through the running API, plus media/sub-ratings by SQL.
Step 2 builds the same posts both ways, for several viewers, and diffs the JSON.
"""
import asyncio, json, os, random, sys
API = "/Users/mariusss/Coding/MusicRant/MusicRantAPI"
PG = "postgresql://bench:bench@localhost:5544/musicrant_bench"
os.environ["DATABASE_URL"] = PG.replace("postgresql://", "postgresql+asyncpg://")
os.environ["MIRROR_DATABASE_URL"] = os.environ["DATABASE_URL"]
os.environ["REDIS_URL"] = "redis://localhost:6399/0"
os.environ["SECRET_KEY"] = "local-loadtest-only-" + "x" * 40
os.environ["RATE_LIMIT_ENABLED"] = "false"
assert not os.path.exists(".env")
sys.path.insert(0, API)
import asyncpg, httpx
from sqlalchemy import select
from app.core.security import create_access_token
from app.core.database import async_session_factory
from app.models.social import Review
from app.models.user import User
import app.api.reviews as new_mod
import legacy_reviews as old_mod

BASE = "http://127.0.0.1:8099"
rng = random.Random(5)


async def make_cases() -> list[int]:
    c = await asyncpg.connect(PG)
    users = [r["id"] for r in await c.fetch("SELECT id FROM users WHERE id BETWEEN 5000 AND 5011 ORDER BY id")]
    await c.execute("UPDATE users SET subscription_tier='PRO' WHERE id = ANY($1::int[])", users[:4])
    names = {r["id"]: r["username"] for r in await c.fetch("SELECT id, username FROM users WHERE id = ANY($1::int[])", users)}
    projects = [r["id"] for r in await c.fetch("SELECT id FROM projects ORDER BY id LIMIT 6")]
    songs = [r["id"] for r in await c.fetch("SELECT id FROM songs ORDER BY id LIMIT 6")]
    seeded = [r["id"] for r in await c.fetch("SELECT id FROM reviews WHERE id BETWEEN 100000 AND 100040 AND is_deleted=false")]
    made: list[int] = []
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as h:
        async def call(uid, method, path, body=None, ok=(200, 201, 204)):
            r = await h.request(method, path, json=body, headers={"Authorization": f"Bearer {create_access_token(uid)}"})
            if r.status_code not in ok:
                print("  !", method, path, r.status_code, r.text[:160])
                return None
            return r.json() if r.content else {}
        u = users
        # plain posts, a mention, a ranked list
        for i in range(4):
            p = await call(u[i], "POST", "/posts", {"text": f"case post {i} hello @{names[u[i+1]]} and @{names[u[i+2]]}",
                                                   "mentions": [{"user_id": u[i+1], "offset": 18, "length": 5}, {"user_id": u[i+2], "offset": 30, "length": 5}]})
            if p: made.append(p["id"])
        lst = await call(u[0], "POST", "/posts", {"text": "my ranking", "ordering": [
            {"content_type": "projects", "object_id": projects[0]}, {"content_type": "songs", "object_id": songs[0]},
            {"content_type": "projects", "object_id": projects[1]}]})
        if lst: made.append(lst["id"])
        # replies: by someone else, by the author (so author_replied), reply to a reply
        base = made[0]
        r1 = await call(u[5], "POST", "/posts", {"text": "a reply", "parent_id": base})
        r2 = await call(u[0], "POST", "/posts", {"text": "author continues", "parent_id": base})
        r3 = await call(u[6], "POST", "/posts", {"text": "nested", "parent_id": r1["id"]}) if r1 else None
        r4 = await call(u[7], "POST", "/posts", {"text": "reply to seeded", "parent_id": seeded[0]})
        made += [x["id"] for x in (r1, r2, r3, r4) if x]
        # reposts of a post, of a review, of a list
        for uid, target in ((u[8], base), (u[9], seeded[1]), (u[10], lst["id"] if lst else base), (u[1], seeded[2])):
            rp = await call(uid, "POST", f"/reviews/{target}/repost")
            if rp: made.append(rp["id"])
        # reviews: first take, re-review (PRO), with category ratings and a mention
        for uid in u[:3]:
            rv = await call(uid, "POST", "/reviews", {"content_type": "projects", "object_id": projects[2], "stars": 4.0, "title": "t1", "text": "first take"})
            if rv: made.append(rv["id"])
            rv2 = await call(uid, "POST", "/reviews", {"content_type": "projects", "object_id": projects[2], "stars": 2.5, "title": "t2",
                                                       "text": f"second take @{names[u[4]]}",
                                                       "mentions": [{"user_id": u[4], "offset": 12, "length": 5}],
                                                       "subreviews": [{"topic": "LYRICS", "stars": 3.5, "text": "note"},
                                                                      {"topic": "PRODUCTION", "stars": 4.5, "text": ""}]})
            if rv2: made.append(rv2["id"])
        rs = await call(u[3], "POST", "/reviews", {"content_type": "songs", "object_id": songs[1], "stars": 5.0, "text": "song review"})
        if rs: made.append(rs["id"])
        # likes and bookmarks by a few viewers
        for uid in u[:6]:
            for target in rng.sample(made, min(6, len(made))):
                await call(uid, "POST", f"/reviews/{target}/like")
                await call(uid, "POST", f"/reviews/{target}/bookmark", {})
        # one deleted post with a reply left under it, one deleted review version
        dp = await call(u[2], "POST", "/posts", {"text": "to be deleted"})
        if dp:
            orphan = await call(u[3], "POST", "/posts", {"text": "reply to a deleted post", "parent_id": dp["id"]})
            await call(u[2], "DELETE", f"/reviews/{dp['id']}")
            made += [dp["id"]] + ([orphan["id"]] if orphan else [])
    # media and category ratings straight into the tables (uploads need S3)
    for rid in made[:3]:
        await c.execute("INSERT INTO review_media (review_id, position, kind, url, width, height, poster_url) VALUES "
                        "($1,0,'IMAGE','https://cdn.test/a.webp',800,600,NULL),($1,1,'VIDEO','https://cdn.test/v.mp4',1280,720,'https://cdn.test/p.webp')", rid)
    sub_cols = [r["column_name"] for r in await c.fetch("SELECT column_name FROM information_schema.columns WHERE table_name='subreviews'")]
    review_ids = [r["id"] for r in await c.fetch("SELECT id FROM reviews WHERE id = ANY($1::int[]) AND content_type IS NOT NULL", made)]
    topic = await c.fetchval("SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid WHERE t.typname ILIKE '%topic%' LIMIT 1")
    if topic and review_ids:
        for rid in review_ids[:2]:
            try:
                await c.execute(f"INSERT INTO subreviews (review_id, topic, stars, text, position) VALUES ($1, '{topic}', 3.5, 'note', 0)", rid)
            except Exception as e:
                print("  ! subreview insert:", str(e)[:120], sub_cols)
    await c.close()
    print("cases:", len(made), "posts")
    return made + seeded[:15]


async def compare(ids: list[int]) -> int:
    viewers = [None, 5000, 5001, 5002, 5005, 5008, 777]
    bad = 0
    checked = 0
    async with async_session_factory() as db:
        rows = list((await db.execute(select(Review).where(Review.id.in_(ids)).order_by(Review.id))).scalars())
        for vid in viewers:
            viewer = await db.get(User, vid) if vid else None
            new = await new_mod.build_review_responses(db, rows, viewer)
            for r, n in zip(rows, new):
                o = await old_mod.build_review_response(db, r, viewer)
                a, b = o.model_dump(mode="json"), n.model_dump(mode="json")
                checked += 1
                if a != b:
                    bad += 1
                    diff = {k: (a[k], b[k]) for k in a if a[k] != b[k]}
                    print(f"MISMATCH review {r.id} viewer {vid}: {json.dumps(diff)[:400]}")
            # the single-post entry point too
            for r in rows[:8]:
                o = await old_mod.build_review_response(db, r, viewer)
                n = await new_mod.build_review_response(db, r, viewer)
                checked += 1
                if o.model_dump(mode="json") != n.model_dump(mode="json"):
                    bad += 1; print(f"MISMATCH (single) review {r.id} viewer {vid}")
    kinds = {}
    for n in new:
        kinds[n.kind] = kinds.get(n.kind, 0) + 1
    feats = dict(media=sum(bool(n.media) for n in new), ordering=sum(bool(n.ordering) for n in new), mentions=sum(bool(n.mentions) for n in new),
                 subreviews=sum(bool(n.subreviews) for n in new), repost_of=sum(n.repost_of is not None for n in new),
                 parent=sum(n.parent is not None for n in new), versions=sum(n.versions_count > 1 for n in new),
                 author_replied=sum(n.author_replied for n in new), deleted=sum(n.is_deleted for n in new),
                 liked=sum(n.liked for n in new), bookmarked=sum(n.bookmarked for n in new), reposted=sum(n.reposted for n in new))
    print(f"compared {checked} builds over {len(rows)} posts x {len(viewers)} viewers: {bad} mismatches")
    print("kinds:", kinds, "| covered (last viewer):", feats)
    return bad


async def main():
    ids = json.load(open("case_ids.json")) if os.path.exists("case_ids.json") else None
    if ids is None:
        ids = await make_cases()
        json.dump(ids, open("case_ids.json", "w"))
    c = await asyncpg.connect(PG)
    extra = [r["id"] for r in await c.fetch("SELECT id FROM reviews WHERE id = ANY($1::int[])", random.Random(9).sample(range(1, 8_000_000), 120))]
    extra += [r["id"] for r in await c.fetch("SELECT id FROM reviews ORDER BY id DESC LIMIT 40")]
    await c.close()
    sys.exit(1 if await compare(sorted(set(ids + extra))) else 0)

asyncio.run(main())
