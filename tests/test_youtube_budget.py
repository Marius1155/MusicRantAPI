"""D9: resolving a YouTube link costs quota only for videos we don't have; per-user soft and
hard limits, trusted contributors, the app-wide stop, and the staff review endpoints.

Runs against the bench Postgres and Redis (`docker compose -f bench/docker-compose.yml up -d`),
skipped without them. Uses real users, resets what it changes, deletes what it creates.
"""
import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.contributors as contributors
import app.api.videos as videos
import app.core.redis as core_redis
import app.workers.notification_tasks as ntasks
from app.core.config import settings
from app.models.media import MusicVideo
from app.models.social import ContributorReview
from app.models.user import User
from app.schemas.video import YoutubeResolveRequest

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")


def _vid(n: int) -> str:
    return f"tst{n:08d}"[:11]


@pytest.fixture
def env(monkeypatch):
    calls, alerts, warnings, pushes = [], [], [], []

    async def fetch(video_id):
        calls.append(video_id)
        return {"youtube_id": video_id, "youtube_url": f"https://www.youtube.com/watch?v={video_id}",
                "title": "T", "channel_name": "C", "release_date": "2020-01-01",
                "duration_ms": 1000, "thumbnail_url": "https://img.youtube.com/x.jpg"}

    monkeypatch.setattr(videos, "fetch_video_metadata", fetch)
    monkeypatch.setattr(videos, "extract_video_id", lambda url: url)
    monkeypatch.setattr(ntasks, "enqueue_contributor_review_alert", lambda uid, n: alerts.append((uid, n)))
    monkeypatch.setattr(ntasks, "enqueue_quota_warning", lambda n: warnings.append(n))
    monkeypatch.setattr(contributors, "enqueue_push", lambda *a, **k: pushes.append(a))
    for name, value in (("YT_RESOLVE_SOFT_LIMIT", 2), ("YT_RESOLVE_HARD_LIMIT", 3),
                        ("YT_RESOLVE_TRUSTED_LIMIT", 5), ("YT_RESOLVE_GLOBAL_WARN", 6),
                        ("YT_RESOLVE_GLOBAL_STOP", 7)):
        monkeypatch.setattr(settings, name, value)
    return SimpleNamespace(calls=calls, alerts=alerts, warnings=warnings, pushes=pushes)


def _run(body):
    async def go():
        engine = create_async_engine(DB_URL)
        r = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            async with engine.connect() as c:
                ids = (await c.execute(text(
                    "SELECT id FROM users WHERE is_active ORDER BY id LIMIT 3"))).scalars().all()
            await r.ping()
        except Exception:
            await engine.dispose()
            await r.aclose()
            pytest.skip("bench Postgres/Redis not reachable")
        core_redis.redis = r
        await r.flushdb()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await body(factory, list(ids))
        finally:
            async with factory() as db:
                await db.execute(delete(ContributorReview).where(ContributorReview.user_id.in_(ids)))
                await db.execute(delete(MusicVideo).where(MusicVideo.youtube_id.like("tst%")))
                await db.execute(update(User).where(User.id.in_(ids)).values(
                    trusted_contributor_at=None, trusted_contributor_by_id=None))
                await db.commit()
            await r.flushdb()
            await r.aclose()
            await engine.dispose()
    asyncio.run(go())


async def _resolve(factory, uid, n):
    async with factory() as db:
        user = await db.get(User, uid)
        try:
            return await videos.resolve_youtube(YoutubeResolveRequest(url=_vid(n)), user, db)
        except HTTPException as e:
            return e.status_code, e.detail


def test_catalog_videos_and_cached_ones_cost_nothing(env):
    async def body(factory, ids):
        async with factory() as db:
            db.add(MusicVideo(title="Ours", number_of_songs=1, release_date="2019-05-05", length=5,
                              youtube=f"https://www.youtube.com/watch?v={_vid(1)}", youtube_id=_vid(1),
                              added_by_id=ids[0]))
            await db.commit()
        r = await _resolve(factory, ids[0], 1)
        assert r.existing_type == "music_video" and r.title == "Ours" and env.calls == []
        await _resolve(factory, ids[0], 2)
        await _resolve(factory, ids[1], 2)  # same video, another user: cached
        assert env.calls == [_vid(2)]
        assert await core_redis.redis.get(f"ytresolve:{contributors.youtube_budget.quota_day()}:all") == "1"
    _run(body)


def test_soft_limit_alerts_staff_once_and_hard_limit_stops(env):
    async def body(factory, ids):
        u = ids[0]
        for n in range(10, 13):
            assert not isinstance(await _resolve(factory, u, n), tuple)
        assert env.alerts == [(u, 2)]
        code, detail = await _resolve(factory, u, 13)
        assert code == 429 and "taking a quick look" in detail
        assert len(env.calls) == 3  # the refused one never reached YouTube
        async with factory() as db:
            page = await contributors.pending_contributors(None, 25, 0, None, db)
        assert [i.user.id for i in page.items] == [u] and page.items[0].resolves_today == 3
    _run(body)


def test_approving_lifts_the_limit_and_revoking_restores_it(env):
    async def body(factory, ids):
        u, staff_id = ids[0], ids[2]
        for n in range(20, 23):
            await _resolve(factory, u, n)
        async with factory() as db:
            staff = await db.get(User, staff_id)
            row = await contributors.approve_contributor(u, staff, db)
        assert row.trusted_at is not None and row.limit_today == 5 and env.pushes
        assert not isinstance(await _resolve(factory, u, 23), tuple)  # 4th, past the old hard limit
        async with factory() as db:
            assert (await contributors.pending_contributors(None, 25, 0, None, db)).total == 0
            trusted = await contributors.trusted_contributors(None, 25, 0, None, db)
            assert [i.user.id for i in trusted.items] == [u]
            await contributors.revoke_contributor(u, await db.get(User, staff_id), db)
        code, _ = await _resolve(factory, u, 24)
        assert code == 429
    _run(body)


def test_dismiss_takes_them_off_pending(env):
    async def body(factory, ids):
        u = ids[0]
        for n in range(30, 32):
            await _resolve(factory, u, n)
        async with factory() as db:
            await contributors.dismiss_contributor(u, await db.get(User, ids[2]), db)
            assert (await contributors.pending_contributors(None, 25, 0, None, db)).total == 0
    _run(body)


def test_app_wide_warning_then_stop(env):
    async def body(factory, ids):
        n = 40
        for uid in ids:  # 3 users x up to 3 each; global warn at 6, stop at 7
            for _ in range(3):
                await _resolve(factory, uid, n)
                n += 1
        assert env.warnings == [6]
        assert len(env.calls) == 7
        code, detail = await _resolve(factory, ids[2], 99)
        assert code == 429 and "paused until tomorrow" in detail
    _run(body)


def test_contributed_videos_list(env):
    async def body(factory, ids):
        async with factory() as db:
            for n in (50, 51):
                db.add(MusicVideo(title=f"V{n}", number_of_songs=1, release_date="2020-01-01", length=1,
                                  youtube=f"https://www.youtube.com/watch?v={_vid(n)}", youtube_id=_vid(n),
                                  added_by_id=ids[1]))
            await db.commit()
            page = await contributors.contributed_videos(ids[1], 25, 0, None, db)
        assert page.total >= 2 and {"V50", "V51"} <= {v.title for v in page.items}
        assert all(v.created_at is not None for v in page.items if v.title in ("V50", "V51"))
    _run(body)


def test_staff_alert_reaches_every_staff_account_and_the_email(monkeypatch):
    import app.integrations.email as email
    from app.models.social import Notification, NotificationType
    from app.models.user import UserRole

    pushes, mails = [], []

    async def push(uid, title, body, data):
        pushes.append((uid, data["type"]))

    async def offline(uid):
        return None

    async def mail(title, detail):
        mails.append(title)

    monkeypatch.setattr(ntasks, "_push_from_worker", push)
    monkeypatch.setattr(ntasks.realtime, "get_presence", offline)
    monkeypatch.setattr(email, "send_staff_alert_email", mail)

    async def body(factory, ids):
        flagged, staff_a, staff_b = ids
        monkeypatch.setattr(ntasks, "async_session_factory", factory)
        async with factory() as db:
            before = dict((await db.execute(select(User.id, User.role).where(User.id.in_(ids)))).all())
            await db.execute(update(User).where(User.id.in_([staff_a, staff_b])).values(role=UserRole.ADMIN))
            await db.commit()
        try:
            await ntasks._notify_contributor_review(flagged, 100)
            async with factory() as db:
                rows = (await db.scalars(select(Notification).where(
                    Notification.type == NotificationType.CONTRIBUTOR_REVIEW))).all()
                assert {r.recipient_id for r in rows} >= {staff_a, staff_b}
                assert all(flagged in r.recent_actor_ids for r in rows if r.recipient_id in (staff_a, staff_b))
            assert {(staff_a, "contributor_review"), (staff_b, "contributor_review")} <= set(pushes)
            assert len(mails) == 1 and "passed the daily video limit" in mails[0]
        finally:
            async with factory() as db:
                await db.execute(delete(Notification).where(Notification.type == NotificationType.CONTRIBUTOR_REVIEW))
                for uid, role in before.items():
                    await db.execute(update(User).where(User.id == uid).values(role=role))
                await db.commit()
    _run(body)
