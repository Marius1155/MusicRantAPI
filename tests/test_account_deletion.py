"""D10: deleting an account removes its data at once, keeps other people's replies (under a
tombstone), and leaves every counter and rating as if the account had never existed.

Runs against the bench Postgres (`docker compose -f bench/docker-compose.yml up -d`) with
three throwaway users; skipped without it.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.integrations.s3_media as s3_media
import app.services.account_deletion as deletion
import app.workers.rating_tasks as rating_tasks
from app.models.messaging import Conversation, ConversationParticipant, Message, MessageType
from app.models.music import Project
from app.models.social import Review, review_likes
from app.models.user import User, user_follows
from app.services import messaging, ratings

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")


@pytest.fixture
def stubs(monkeypatch):
    removed = []

    async def delete_media(key):
        removed.append(key)

    class NoRedis:
        async def delete(self, *keys):
            return 0

    monkeypatch.setattr(s3_media, "delete_media", delete_media)

    async def revoke(sealed):
        removed.append(f"apple:{sealed}")
        return True

    import app.integrations.apple_signin as apple_signin
    monkeypatch.setattr(apple_signin, "revoke", revoke)
    monkeypatch.setattr(deletion.core_redis, "redis", NoRedis())
    monkeypatch.setattr(rating_tasks, "enqueue_artist_rating_recompute", lambda ids: None)
    monkeypatch.setattr(rating_tasks, "enqueue_series_rating_recompute", lambda ids: None)
    return removed


def test_account_and_its_data_go_others_replies_stay(stubs):
    async def go():
        engine = create_async_engine(DB_URL)
        try:
            async with engine.connect() as c:
                project_id = (await c.execute(text("SELECT id FROM projects ORDER BY id LIMIT 1"))).scalar()
        except Exception:
            await engine.dispose()
            pytest.skip("bench Postgres not reachable")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tag = uuid.uuid4().hex[:8]
        made_users: list[int] = []
        conv_id = other_id = group_id = None
        try:
            async with factory() as db:
                a, b, c = (User(username=f"t{n}{tag}", email=f"t{n}{tag}@example.invalid",
                                is_verified=True, search_text="") for n in "abc")
                a.apple_refresh_token = "sealed-token"
                db.add_all([a, b, c])
                await db.flush()
                made_users = [a.id, b.id, c.id]
                await db.execute(insert(user_follows).values([
                    {"follower_id": a.id, "followed_id": b.id}, {"follower_id": c.id, "followed_id": a.id}]))
                b.followers_count, c.following_count = 1, 1

                lonely = Review(user_id=a.id, text="no replies")
                replied = Review(user_id=a.id, text="has a reply")
                theirs = Review(user_id=b.id, text="b's post", comments_count=1, likes_count=1)
                db.add_all([lonely, replied, theirs])
                await db.flush()
                reply_by_b = Review(user_id=b.id, text="reply", parent_id=replied.id, root_id=replied.id)
                reply_by_a = Review(user_id=a.id, text="a replies", parent_id=theirs.id, root_id=theirs.id)
                rating = Review(user_id=a.id, content_type="projects", object_id=project_id, stars=4.5)
                db.add_all([reply_by_b, reply_by_a, rating])
                replied.comments_count = 1
                await db.flush()
                await db.execute(insert(review_likes).values(user_id=a.id, review_id=theirs.id))
                before = (await db.get(Project, project_id)).reviews_count
                await ratings.apply_contributions(db, "projects", project_id, a, 4.5, [])

                conv = Conversation(is_group=False, created_by_id=a.id)
                db.add(conv)
                await db.flush()
                conv_id = conv.id
                db.add_all([ConversationParticipant(conversation_id=conv.id, user_id=a.id, accepted=True),
                            ConversationParticipant(conversation_id=conv.id, user_id=b.id, accepted=True)])
                db.add(Message(conversation_id=conv.id, sender_id=a.id, message_type=MessageType.TEXT, text="hi"))
                # One file of each stored kind, plus a voice message b forwarded (its file must stay).
                for kind in (MessageType.IMAGE, MessageType.VIDEO, MessageType.AUDIO):
                    db.add(Message(conversation_id=conv.id, sender_id=a.id, message_type=kind,
                                   public_id=f"dm/{tag}/{kind.value}", media_url="https://example.invalid/m"))
                for sender in (a.id, b.id):
                    db.add(Message(conversation_id=conv.id, sender_id=sender, message_type=MessageType.AUDIO,
                                   public_id=f"dm/{tag}/forwarded", media_url="https://example.invalid/m"))
                await db.flush()
                # The inbox preview is a copy of a's last text, b having reacted to it since.
                last = Message(conversation_id=conv.id, sender_id=a.id, message_type=MessageType.TEXT, text="secret")
                db.add(last)
                await db.flush()
                conv.latest_message_id, conv.latest_message_text = last.id, "secret"
                conv.latest_message_sender_id = b.id
                # A chat where b spoke last keeps its preview.
                other = Conversation(is_group=False, created_by_id=b.id)
                db.add(other)
                await db.flush()
                other_id = other.id
                bs = Message(conversation_id=other.id, sender_id=b.id, message_type=MessageType.TEXT, text="b's")
                db.add_all([Message(conversation_id=other.id, sender_id=a.id, message_type=MessageType.TEXT, text="x"), bs])
                await db.flush()
                other.latest_message_id, other.latest_message_text = bs.id, "b's"
                # A group a was removed from: event lines name a as actor and as target.
                group = Conversation(is_group=True, created_by_id=b.id, name="g")
                db.add(group)
                await db.flush()
                group_id = group.id
                db.add_all([ConversationParticipant(conversation_id=group.id, user_id=a.id, accepted=True,
                                                    left_at=datetime.now(timezone.utc)),
                            ConversationParticipant(conversation_id=group.id, user_id=b.id, accepted=True)])
                await messaging.add_system_message(db, group, a, "added", [c.id])
                await messaging.add_system_message(db, group, b, "added", [c.id])
                await messaging.add_system_message(db, group, b, "removed", [a.id, c.id])
                await db.commit()
                ids = dict(lonely=lonely.id, replied=replied.id, theirs=theirs.id, reply_by_b=reply_by_b.id,
                           reply_by_a=reply_by_a.id, rating=rating.id, a=a.id, b=b.id, c=c.id)

            async with factory() as db:
                assert await deletion.delete_account_data(db, ids["a"]) is True

            async with factory() as db:
                assert await db.get(User, ids["a"]) is None
                assert await db.get(Review, ids["lonely"]) is None
                assert await db.get(Review, ids["reply_by_a"]) is None
                assert await db.get(Review, ids["rating"]) is None
                tomb = await db.get(Review, ids["replied"])
                assert tomb.is_deleted and tomb.text == ""
                assert tomb.user_id == await deletion.placeholder_user_id(db)
                assert (await db.get(Review, ids["reply_by_b"])).text == "reply"
                theirs = await db.get(Review, ids["theirs"])
                assert theirs.comments_count == 0 and theirs.likes_count == 0
                assert (await db.get(User, ids["b"])).followers_count == 0
                assert (await db.get(User, ids["c"])).following_count == 0
                assert (await db.get(Project, project_id)).reviews_count == before
                msgs = (await db.scalars(select(Message).where(Message.conversation_id == conv_id))).all()
                gone = [m for m in msgs if m.sender_id is None]
                assert len(gone) == 6
                assert all(m.is_deleted and m.text is None and m.public_id is None for m in gone)
                kept = [m for m in msgs if m.sender_id == ids["b"]]
                assert len(kept) == 1 and kept[0].public_id == f"dm/{tag}/forwarded"
                assert (await db.get(Conversation, conv_id)).latest_message_text == "Message deleted"
                assert (await db.get(Conversation, other_id)).latest_message_text == "b's"
                lines = (await db.scalars(select(Message).where(Message.conversation_id == group_id)
                                          .order_by(Message.id))).all()
                assert [messaging.system_text(m.system_event) for m in lines] == [
                    f"Deleted account added tc{tag}",
                    f"tb{tag} added tc{tag}",
                    f"tb{tag} removed Deleted account and tc{tag}",
                ]
                assert ((await db.get(Conversation, group_id)).latest_message_text
                        == f"tb{tag} removed Deleted account and tc{tag}")
            for kind in ("IMAGE", "VIDEO", "AUDIO"):
                assert f"dm/{tag}/{kind}" in stubs
            assert f"dm/{tag}/forwarded" not in stubs
            assert f"users/{ids['a']}" in stubs
            assert "apple:sealed-token" in stubs  # Apple tokens revoked
            async with factory() as db:
                assert await deletion.delete_account_data(db, ids["a"]) is False  # idempotent
        finally:
            async with factory() as db:
                await db.execute(delete(Conversation).where(Conversation.id.in_([conv_id, other_id, group_id])))
                if made_users:
                    await db.execute(delete(Review).where(Review.user_id.in_(made_users)))
                    placeholder = await db.scalar(select(User.id).where(User.username == deletion.PLACEHOLDER_USERNAME))
                    if placeholder:
                        await db.execute(delete(Review).where(Review.user_id == placeholder))
                        await db.execute(delete(User).where(User.id == placeholder))
                    await db.execute(delete(User).where(User.id.in_(made_users)))
                await db.commit()
            await engine.dispose()
    asyncio.run(go())
