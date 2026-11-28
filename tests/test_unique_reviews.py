"""D16: the unique indexes from migration 0087, against the bench Postgres (migrated to head);
skipped without it. Throwaway users and rows, removed afterwards."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.reviews as reviews_api
from app.models.music import Project
from app.models.social import Review
from app.models.user import User
from app.schemas.review import CreateReviewRequest
from app.services.song_merge import _resolve_double_reviews

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")


@pytest.fixture
def quiet(monkeypatch):
    for name in ("enqueue_repost_notification", "enqueue_affinity_cache_sync", "enqueue_fanout_post",
                 "enqueue_artist_rating_recompute", "enqueue_series_rating_recompute",
                 "enqueue_artist_affinity_update", "enqueue_mention_notification"):
        monkeypatch.setattr(reviews_api, name, lambda *a, **k: None)
    monkeypatch.setattr(reviews_api.search_tasks, "enqueue_post_sync", lambda *a, **k: None)


def _run(body):
    async def go():
        engine = create_async_engine(DB_URL, pool_size=4)
        try:
            async with engine.connect() as c:
                ok = (await c.execute(text("SELECT 1 FROM pg_class WHERE relname = 'uq_reviews_one_latest'"))).scalar()
        except Exception:
            ok = None
        if not ok:
            await engine.dispose()
            pytest.skip("bench Postgres at migration 0087 not reachable")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tag = uuid.uuid4().hex[:8]
        users = []
        try:
            async with factory() as db:
                for n in "ab":
                    u = User(username=f"u{n}{tag}", email=f"u{n}{tag}@example.invalid", is_verified=True, search_text="")
                    db.add(u)
                    users.append(u)
                await db.commit()
            await body(factory, [u.id for u in users])
        finally:
            async with factory() as db:
                ids = [u.id for u in users]
                await db.execute(delete(Review).where(Review.user_id.in_(ids)))
                await db.execute(delete(User).where(User.id.in_(ids)))
                await db.commit()
            await engine.dispose()
    asyncio.run(go())


def test_racing_reposts_make_one(quiet):
    async def body(factory, ids):
        author, fan = ids
        async with factory() as db:
            post = Review(user_id=author, text="original")
            db.add(post)
            await db.commit()

        async def repost():
            async with factory() as db:
                return await reviews_api.repost_review(post.id, await db.get(User, fan), db)

        a, b = await asyncio.gather(repost(), repost())
        assert a.id == b.id
        async with factory() as db:
            rows = (await db.scalars(select(Review).where(Review.repost_of_id == post.id))).all()
            assert len(rows) == 1
            assert (await db.get(Review, post.id)).reposts_count == 1
    _run(body)


def test_racing_reviews_make_one_and_count_once(quiet):
    async def body(factory, ids):
        async with factory() as db:
            project_id = (await db.execute(text(
                "SELECT id FROM projects WHERE release_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND release_date <= to_char(now(), 'YYYY-MM-DD') ORDER BY id LIMIT 1"
            ))).scalar()
            before = (await db.get(Project, project_id)).reviews_count

        async def review():
            async with factory() as db:
                req = CreateReviewRequest(content_type="projects", object_id=project_id, stars=4.0)
                try:
                    return await reviews_api.create_review(req, await db.get(User, ids[0]), db)
                except HTTPException as e:
                    return e.status_code

        results = await asyncio.gather(review(), review())
        codes = [r for r in results if isinstance(r, int)]
        assert len(codes) == 1 and codes[0] == 409
        async with factory() as db:
            latest = (await db.scalars(select(Review).where(
                Review.user_id == ids[0], Review.object_id == project_id, Review.is_latest.is_(True)))).all()
            assert len(latest) == 1
            assert (await db.get(Project, project_id)).reviews_count == before + 1
            # put the project's counts back
            from app.services import ratings
            await ratings.retract_contributions(db, "projects", project_id, await db.get(User, ids[0]), 4.0, [])
            await db.commit()
    _run(body)


def test_deleting_a_latest_review_promotes_the_previous_one(quiet):
    async def body(factory, ids):
        now = datetime.now(timezone.utc)
        async with factory() as db:
            old = Review(user_id=ids[0], content_type="songs", object_id=2_000_000_001, stars=3,
                         is_latest=False, date_created=now - timedelta(days=1))
            new = Review(user_id=ids[0], content_type="songs", object_id=2_000_000_001, stars=4,
                         is_latest=True, date_created=now)
            db.add_all([old, new])
            await db.commit()
        async with factory() as db:
            await reviews_api._take_down(db, await db.get(Review, new.id))
            await db.commit()
            assert (await db.get(Review, old.id)).is_latest is True
    _run(body)


def test_song_merge_order_survives_the_index(quiet):
    async def body(factory, ids):
        winner, loser = 2_000_000_011, 2_000_000_012
        now = datetime.now(timezone.utc)
        async with factory() as db:
            older = Review(user_id=ids[0], content_type="songs", object_id=winner, stars=2,
                           is_latest=True, date_created=now - timedelta(days=2))
            newer = Review(user_id=ids[0], content_type="songs", object_id=loser, stars=5,
                           is_latest=True, date_created=now)
            db.add_all([older, newer])
            await db.commit()
        async with factory() as db:
            assert await _resolve_double_reviews(db, winner, loser) == 1
            await db.execute(update(Review).where(Review.content_type == "songs", Review.object_id == loser)
                             .values(object_id=winner))
            await db.commit()
            latest = (await db.scalars(select(Review).where(
                Review.object_id == winner, Review.is_latest.is_(True)))).all()
            assert [r.id for r in latest] == [newer.id]
    _run(body)
