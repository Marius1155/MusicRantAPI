"""D7: a message request pushes once (no text), strangers get 20 new requests a day, and a
declined request stops the same sender opening another for 30 days.

Runs against the bench Postgres and Redis (`docker compose -f bench/docker-compose.yml up -d`),
skipped without them. Uses users who don't follow each other and deletes what it creates.
"""
import asyncio
import os

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.redis as core_redis
import app.services.messaging as svc
from app.core.config import settings
from app.models.messaging import Conversation, ConversationParticipant, Message
from app.models.user import User

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")

STRANGERS = text("""
SELECT a.id, b.id FROM users a JOIN users b ON b.id > a.id
WHERE a.id < 300 AND b.id < 300 AND a.is_active AND b.is_active
  AND NOT EXISTS (SELECT 1 FROM user_follows f WHERE (f.follower_id, f.followed_id) IN ((a.id, b.id), (b.id, a.id)))
ORDER BY a.id, b.id LIMIT 30
""")


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(svc, "enqueue_push", lambda uid, title, body, data: sent.append((uid, title, body)))

    async def nobody_online(ids):
        return set()

    async def publish_many(ids, event):
        return None

    monkeypatch.setattr(svc.realtime, "online_among", nobody_online)
    monkeypatch.setattr(svc.realtime, "publish_many", publish_many)
    return sent


def _run(body):
    async def go():
        engine = create_async_engine(DB_URL)
        r = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            async with engine.connect() as c:
                pairs = (await c.execute(STRANGERS)).all()
            await r.ping()
        except Exception:
            await engine.dispose()
            await r.aclose()
            pytest.skip("bench Postgres/Redis not reachable")
        svc.redis, core_redis.redis = r, r
        await r.flushdb()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        created: list[int] = []
        try:
            await body(factory, pairs, created)
        finally:
            async with factory() as db:
                if created:
                    await db.execute(delete(Message).where(Message.conversation_id.in_(created)))
                    await db.execute(delete(ConversationParticipant).where(ConversationParticipant.conversation_id.in_(created)))
                    await db.execute(delete(Conversation).where(Conversation.id.in_(created)))
                    await db.commit()
            await r.flushdb()
            await r.aclose()
            await engine.dispose()
    asyncio.run(go())


async def _open(factory, me_id, other_id, created):
    async with factory() as db:
        me = await db.get(User, me_id)
        conv, new = await svc.find_or_create_dm(db, me, other_id)
        await db.commit()
        if new:
            created.append(conv.id)
        return conv, new


async def _deliver(factory, conv_id, sender_id):
    async with factory() as db:
        conv, sender = await db.get(Conversation, conv_id), await db.get(User, sender_id)
        await svc.deliver(db, conv, {"type": "message"}, sender, push_preview="hey there")


def test_a_request_pushes_once_without_its_text(pushes):
    async def body(factory, pairs, created):
        a, b = pairs[0]
        conv, new = await _open(factory, a, b, created)
        assert new
        for _ in range(3):
            await _deliver(factory, conv.id, a)
        assert len(pushes) == 1 and pushes[0][0] == b
        assert pushes[0][2] == "wants to send you a message"
        async with factory() as db:
            await svc.accept_request(db, conv.id, await db.get(User, b))
            await db.commit()
        await _deliver(factory, conv.id, a)
        assert pushes[-1] == (b, pushes[-1][1], "hey there")  # accepted: normal pushes
    _run(body)


def test_declining_stops_new_requests_from_that_sender(pushes):
    async def body(factory, pairs, created):
        a, b = pairs[0]
        conv, _ = await _open(factory, a, b, created)
        async with factory() as db:
            await svc.decline_request(db, conv.id, await db.get(User, b))
            await db.commit()
        again, new = await _open(factory, a, b, created)
        assert not new and again.id == conv.id  # back into the declined chat, silently
        await _deliver(factory, again.id, a)
        assert pushes == []  # they left it: nothing reaches them
        # the decliner can still start a chat themselves
        mine, new = await _open(factory, b, a, created)
        assert new and mine.id != conv.id
    _run(body)


def test_twenty_new_requests_a_day(pushes, monkeypatch):
    monkeypatch.setattr(settings, "DM_REQUESTS_PER_DAY", 3)

    async def body(factory, pairs, created):
        sender = pairs[0][0]
        targets = [b for a, b in pairs if a == sender][:4]
        assert len(targets) == 4
        for t in targets[:3]:
            assert (await _open(factory, sender, t, created))[1]
        assert not (await _open(factory, sender, targets[0], created))[1]  # existing chat: fine
        with pytest.raises(HTTPException) as e:
            await _open(factory, sender, targets[3], created)
        assert e.value.status_code == 429
    _run(body)
