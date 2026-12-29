"""Delete an account and its data now, at the user's request (audit D10; no grace period).

What goes: the user row and everything keyed to it (and their Sign in with Apple tokens are
revoked at Apple) (follows, likes, bookmarks, settings,
devices, favourites, saved gifs, search history, blocks, mutes, affinity, notifications,
reports they filed, video jobs), every post, review, reply and repost they wrote, their
ratings (retracted from every object's average), their message content and media, and
their images in storage.

What stays, and why: someone else's reply under one of their posts. That post becomes an
empty tombstone ("deleted") owned by a shared placeholder account, so the other person's
reply keeps its thread, the same as when a single post with replies is deleted. Other
people's messages in a shared chat stay; theirs in it become "deleted".
"""
from __future__ import annotations

import logging

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import feed_keys
from app.core import redis as core_redis
from app.integrations import s3_media
from app.models.messaging import ConversationParticipant, Conversation, Message, MessageType
from app.models.social import Bookmark, Review, review_likes
from app.models.user import User, user_follows
from app.services.counters import bump_review_counter

logger = logging.getLogger(__name__)

# Owner of tombstones left behind by deleted accounts. Inactive, so it has no profile,
# never shows in search, and can't sign in.
PLACEHOLDER_USERNAME = "deleted_account"
DELETED_NAME = "Deleted account"
PLACEHOLDER_EMAIL = "deleted-account@deleted.invalid"


async def placeholder_user_id(db: AsyncSession) -> int:
    uid = await db.scalar(select(User.id).where(User.username == PLACEHOLDER_USERNAME))
    if uid is not None:
        return uid
    user = User(
        username=PLACEHOLDER_USERNAME, email=PLACEHOLDER_EMAIL, display_name=DELETED_NAME,
        hashed_password=None, is_active=False, is_verified=True, search_text="",
    )
    db.add(user)
    await db.flush()
    return user.id


async def delete_account_data(db: AsyncSession, user_id: int) -> bool:
    """Everything in the module docstring, committed at the end. Idempotent: False if the
    account is already gone. A failure part-way rolls back and can simply be retried."""
    from app.api.reviews import _take_down  # the single-post delete, reused per post
    from app.services.messaging import ensure_an_admin

    user = await db.get(User, user_id)
    if user is None or user.username == PLACEHOLDER_USERNAME:
        return False
    apple_token = user.apple_refresh_token

    # Their posts, newest first: a reply of theirs is handled before its parent, so the
    # parent only survives as a tombstone if someone else still replies under it.
    affected_artists: set[int] = set()
    affected_series: set[int] = set()
    review_ids = list((await db.scalars(
        select(Review.id).where(Review.user_id == user_id).order_by(Review.id.desc())
    )).all())
    for rid in review_ids:
        review = await db.get(Review, rid)
        if review is None:  # a repost of theirs already removed with its original
            continue
        artists, series = await _take_down(db, review)
        affected_artists |= artists
        affected_series |= series
    placeholder = await placeholder_user_id(db)
    await db.execute(update(Review).where(Review.user_id == user_id).values(user_id=placeholder))

    # Counters on other people's rows that the cascades below would leave too high.
    for rid in (await db.scalars(select(review_likes.c.review_id).where(review_likes.c.user_id == user_id))).all():
        await bump_review_counter(db, rid, Review.likes_count, -1)
    for rid in (await db.scalars(select(Bookmark.review_id).where(Bookmark.user_id == user_id))).all():
        await bump_review_counter(db, rid, Review.bookmarks_count, -1)
    await db.execute(
        update(User).where(User.id.in_(
            select(user_follows.c.followed_id).where(user_follows.c.follower_id == user_id)
        )).values(followers_count=func.greatest(User.followers_count - 1, 0))
    )
    await db.execute(
        update(User).where(User.id.in_(
            select(user_follows.c.follower_id).where(user_follows.c.followed_id == user_id)
        )).values(following_count=func.greatest(User.following_count - 1, 0))
    )

    await scrub_messages(db, [user_id])
    groups = list((await db.scalars(
        select(ConversationParticipant.conversation_id)
        .join(Conversation, Conversation.id == ConversationParticipant.conversation_id)
        .where(ConversationParticipant.user_id == user_id, Conversation.is_group.is_(True))
    )).all())

    await db.delete(user)
    await db.flush()
    for conv_id in groups:
        await ensure_an_admin(db, conv_id)  # they may have been a group's last admin
    await db.commit()

    # Outside the transaction, best-effort: Apple, storage, caches, search, rating roll-ups.
    if apple_token:
        # Apple requires revoking Sign in with Apple tokens when the account is deleted.
        from app.integrations import apple_signin
        await apple_signin.revoke(apple_token)
    await s3_media.delete_media(f"users/{user_id}")
    await _drop_redis_keys(user_id)
    await _after_commit(db, user_id, review_ids, affected_artists, affected_series)
    logger.info("Deleted account %s (%d posts)", user_id, len(review_ids))
    return True


async def scrub_messages(db: AsyncSession, user_ids: list[int]) -> None:
    """Their message files go unless a forwarded copy elsewhere still points at one; the
    messages stay in others' chats as "deleted" so replies and receipts keep their place.
    Shared by a user's own deletion and the purge of staff-closed accounts."""
    from app.services.messaging import DELETED_PREVIEW, media_resource_type

    media = (await db.execute(
        select(Message.public_id, Message.message_type)
        .where(Message.sender_id.in_(user_ids), Message.public_id.is_not(None))
    )).all()
    for public_id, mtype in media:
        if media_resource_type(mtype) is None:
            continue
        still_referenced = await db.scalar(
            select(Message.id).where(
                Message.public_id == public_id, Message.sender_id.notin_(user_ids),
                Message.is_deleted.is_(False),
            ).limit(1)
        )
        if still_referenced is None:
            await s3_media.delete_media(public_id)
    # The inbox keeps a copy of each chat's latest message. Matched on the message, not on
    # latest_message_sender_id: a reaction changes that to whoever reacted. Group event lines
    # stay readable instead, with the name replaced (_scrub_event_names).
    await db.execute(
        update(Conversation)
        .where(Conversation.latest_message_id.in_(
            select(Message.id).where(Message.sender_id.in_(user_ids),
                                     Message.message_type != MessageType.SYSTEM)))
        .values(latest_message_text=DELETED_PREVIEW)
    )
    await db.execute(
        update(Message).where(Message.sender_id.in_(user_ids))
        .values(is_deleted=True, text=None, media_url=None, public_id=None,
                poster_url=None, gif_id=None)
    )
    await _scrub_event_names(db, user_ids)


async def _scrub_event_names(db: AsyncSession, user_ids: list[int]) -> None:
    """Group event lines ("Ana added Bob") store names, whoever wrote the line. Theirs become
    "Deleted account", there and in the inbox preview. Leaving a group keeps the participant
    row, so those rows cover every group they were ever in."""
    from app.services.messaging import system_text

    ids = set(user_ids)
    lines = (await db.scalars(
        select(Message).where(
            Message.conversation_id.in_(select(ConversationParticipant.conversation_id)
                                        .where(ConversationParticipant.user_id.in_(user_ids))),
            Message.message_type == MessageType.SYSTEM,
            or_(Message.system_event["actor_id"].as_integer().in_(user_ids),
                *(Message.system_event.contains({"target_ids": [uid]}) for uid in user_ids)),
        )
    )).all()
    for line in lines:
        old = line.system_event
        new = dict(old)
        if old.get("actor_id") in ids:
            new["actor_name"] = DELETED_NAME
        new["target_names"] = [
            DELETED_NAME if uid in ids else name
            for uid, name in zip(old.get("target_ids") or [], old.get("target_names") or [])
        ]
        line.system_event = new
        # Only where the preview still shows this line: a reaction may have replaced it.
        await db.execute(
            update(Conversation)
            .where(Conversation.latest_message_id == line.id,
                   Conversation.latest_message_text == system_text(old)[:140])
            .values(latest_message_text=system_text(new)[:140])
        )
    await db.flush()


async def _drop_redis_keys(user_id: int) -> None:
    keys = [
        feed_keys.current_feed(user_id), feed_keys.feed_version(user_id), feed_keys.seen(user_id),
        feed_keys.artist_affinity(user_id), feed_keys.primary(user_id), feed_keys.network_likes(user_id),
        feed_keys.affinity_scores(user_id), feed_keys.fans(user_id), feed_keys.active(user_id),
    ]
    try:
        await core_redis.redis.delete(*keys)
    except Exception:
        logger.warning("redis cleanup failed for deleted account %s", user_id, exc_info=True)


async def _after_commit(db, user_id, review_ids, artists, series) -> None:
    from app.search import indexing
    from app.workers.rating_tasks import enqueue_artist_rating_recompute, enqueue_series_rating_recompute

    await indexing.best_effort(indexing.sync_users(db, [user_id]))
    await indexing.best_effort(indexing.sync_posts(db, review_ids))
    enqueue_artist_rating_recompute(artists)
    enqueue_series_rating_recompute(series)
