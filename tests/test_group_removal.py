"""Removed from a group: it stays in your inbox, readable up to your removal and no further.

Runs against the bench Postgres (`docker compose -f bench/docker-compose.yml up -d`),
skipped without it. Everything happens in one rolled-back transaction.
"""
import asyncio
import os

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.api.messaging as api
import app.services.messaging as svc
from app.models.messaging import Conversation, ConversationParticipant, MessageType, ParticipantRole
from app.models.user import User

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")


@pytest.fixture
def group(monkeypatch):
    """run(body): body(db, conv, admin, bob, cara, published) inside a throwaway group."""
    published = []

    async def publish(uid, event):
        published.append((uid, event["type"]))

    async def publish_many(ids, event):
        published.extend((uid, event["type"]) for uid in ids)

    monkeypatch.setattr(svc.realtime, "publish", publish)
    monkeypatch.setattr(svc.realtime, "publish_many", publish_many)

    def run(body):
        async def go():
            engine = create_async_engine(DB_URL)
            try:
                conn = await engine.connect()
            except Exception:
                await engine.dispose()
                pytest.skip("bench Postgres not reachable")
            outer = await conn.begin()
            # commit() inside the endpoints only releases a savepoint
            db = AsyncSession(bind=conn, expire_on_commit=False,
                              join_transaction_mode="create_savepoint")
            try:
                users = (await db.execute(
                    select(User).where(User.is_active.is_(True)).order_by(User.id).limit(3))).scalars().all()
                admin, bob, cara = users
                conv = Conversation(is_group=True, name="Test group", created_by_id=admin.id,
                                    last_activity_at=svc._now())
                db.add(conv)
                await db.flush()
                for u in users:
                    db.add(ConversationParticipant(
                        conversation_id=conv.id, user_id=u.id, accepted=True,
                        role=ParticipantRole.ADMIN if u is admin else ParticipantRole.MEMBER,
                        joined_at=svc._now()))
                await db.commit()
                await body(db, conv, admin, bob, cara, published)
            finally:
                await db.close()
                await outer.rollback()
                await conn.close()
                await engine.dispose()
        asyncio.run(go())
    return run


async def _say(db, conv, user, text):
    message, _ = await svc.send_message(db, conv, user, message_type=MessageType.TEXT, text=text)
    await db.commit()
    return message


async def _inbox(db, conv, user, **kw):
    items, _ = await api._list_conversations(db, user.id, requests=False, cursor=None, limit=50, **kw)
    return next((i for i in items if i["id"] == conv.id), None)


async def _history(db, conv, user):
    page = await api.message_history(conv.id, cursor=None, limit=50, current_user=user, db=db)
    return [m.text or (m.system or {}).get("action") for m in page.items]


async def _refused(coro, code=404):
    with pytest.raises(HTTPException) as e:
        await coro
    assert e.value.status_code == code


def test_a_removed_member_keeps_the_history_up_to_then(group):
    async def body(db, conv, admin, bob, cara, published):
        before = await _say(db, conv, admin, "before")
        published.clear()
        await api.remove_member(conv.id, bob.id, current_user=admin, db=db)
        assert (bob.id, svc.realtime.EV_CONVERSATION_UPDATE) in published
        after = await _say(db, conv, admin, "secret plans")

        row = await _inbox(db, conv, bob)
        assert row["removed"] and row["unread_count"] == 0 and row["member_count"] is None
        assert "secret" not in row["latest_message_text"] and row["latest_message_id"] < after.id

        assert await _history(db, conv, bob) == ["removed", "before"]
        detail = await api.get_conversation(conv.id, current_user=bob, db=db)
        assert detail.removed
        assert {p.user.id for p in detail.participants} == {admin.id, bob.id, cara.id}
        assert all((p.last_read_message_id or 0) < after.id for p in detail.participants)

        # read-only
        await _refused(svc.require_member(db, conv.id, bob.id))
        await svc.require_reader(db, conv.id, bob.id, before.id)
        await _refused(svc.require_reader(db, conv.id, bob.id, after.id))
        # the others carry on as usual
        row = await _inbox(db, conv, cara)
        assert not row["removed"] and row["latest_message_text"] == "secret plans" and row["member_count"] == 2
    group(body)


def test_deleting_it_afterwards_takes_it_out_of_the_inbox(group):
    async def body(db, conv, admin, bob, cara, published):
        await api.remove_member(conv.id, bob.id, current_user=admin, db=db)
        await api.delete_conversation(conv.id, current_user=bob, db=db)
        assert await _inbox(db, conv, bob) is None
        await _refused(svc.require_reader(db, conv.id, bob.id))
    group(body)


def test_leaving_by_yourself_keeps_nothing(group):
    async def body(db, conv, admin, bob, cara, published):
        await api.remove_member(conv.id, bob.id, current_user=bob, db=db)
        assert await _inbox(db, conv, bob) is None
        await _refused(svc.require_reader(db, conv.id, bob.id))
    group(body)


def test_being_added_back_lifts_the_limit(group, monkeypatch):
    async def yes(*_):
        return True

    async def no(*_):
        return False
    monkeypatch.setattr(svc, "follows", yes)
    monkeypatch.setattr(svc, "is_blocked_either", no)

    async def body(db, conv, admin, bob, cara, published):
        await api.remove_member(conv.id, bob.id, current_user=admin, db=db)
        await svc.add_members(db, conv, admin, [bob.id])
        await db.commit()
        row = await _inbox(db, conv, bob)
        assert row is not None and not row["removed"]
        await _say(db, conv, admin, "welcome back")
        assert (await _history(db, conv, bob))[0] == "welcome back"
    group(body)


def test_a_cancelled_invite_leaves_nothing_behind(group):
    async def body(db, conv, admin, bob, cara, published):
        p = await svc.require_member(db, conv.id, bob.id)
        p.accepted = False
        await db.commit()
        await api.remove_member(conv.id, bob.id, current_user=admin, db=db)
        assert await _inbox(db, conv, bob) is None
        await _refused(svc.require_reader(db, conv.id, bob.id))
    group(body)
