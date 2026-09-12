"""Messaging core: conversations (DM + group), message requests, sends, edits, reactions,
receipts, and realtime delivery.

Delivery: after the DB write commits, `deliver` publishes the event to each recipient's
Redis channel (any instance with their socket pushes it) and sends an FCM push to recipients
who aren't connected (gated by mute + settings). Read/delivered receipts are per-participant
high-water marks, so group "seen by N" is a cheap count.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import realtime
from app.core.config import settings
from app.models.messaging import (
    Conversation, ConversationParticipant, Message, MessageReaction, MessageType, ParticipantRole,
)
from app.models.user import User, UserSettings
from app.services.relationships import follows, is_blocked_either
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# Lookups

async def get_participant(db: AsyncSession, conv_id: int, user_id: int) -> ConversationParticipant | None:
    return await db.scalar(
        select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conv_id,
            ConversationParticipant.user_id == user_id,
            ConversationParticipant.left_at.is_(None),
        )
    )


async def require_member(db: AsyncSession, conv_id: int, user_id: int) -> ConversationParticipant:
    p = await get_participant(db, conv_id, user_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return p


async def active_participants(db: AsyncSession, conv_id: int) -> list[ConversationParticipant]:
    return list((await db.execute(
        select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conv_id,
            ConversationParticipant.left_at.is_(None),
        )
    )).scalars().all())


async def _is_admin(db: AsyncSession, conv_id: int, user_id: int) -> bool:
    p = await get_participant(db, conv_id, user_id)
    return p is not None and p.role == ParticipantRole.ADMIN


# Conversation creation

async def _find_dm(db: AsyncSession, a: int, b: int) -> Conversation | None:
    mine = select(ConversationParticipant.conversation_id).where(
        ConversationParticipant.user_id == a, ConversationParticipant.left_at.is_(None)
    )
    return await db.scalar(
        select(Conversation)
        .join(ConversationParticipant, ConversationParticipant.conversation_id == Conversation.id)
        .where(
            Conversation.is_group.is_(False),
            Conversation.id.in_(mine),
            ConversationParticipant.user_id == b,
            ConversationParticipant.left_at.is_(None),
        )
        .limit(1)
    )


async def find_or_create_dm(db: AsyncSession, me: User, other_id: int) -> tuple[Conversation, bool]:
    """Get the existing 1:1 conversation with `other`, or create one. If `other` doesn't
    follow me it starts as a pending request (their participant is unaccepted)."""
    if other_id == me.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't message yourself.")
    other = await db.get(User, other_id)
    if other is None or not other.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    if await is_blocked_either(db, me.id, other_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't message this user.")

    existing = await _find_dm(db, me.id, other_id)
    if existing is not None:
        return existing, False

    conv = Conversation(is_group=False, created_by_id=me.id, last_activity_at=_now())
    db.add(conv)
    await db.flush()
    recipient_follows_me = await follows(db, other_id, me.id)
    db.add(ConversationParticipant(conversation_id=conv.id, user_id=me.id, accepted=True))
    db.add(ConversationParticipant(
        conversation_id=conv.id, user_id=other_id, accepted=recipient_follows_me))
    await db.flush()
    return conv, True


async def create_group(db: AsyncSession, creator: User, name: str, member_ids: list[int]) -> Conversation:
    member_ids = [m for m in dict.fromkeys(member_ids) if m != creator.id]
    if not member_ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A group needs at least one other member.")
    if len(member_ids) + 1 > settings.MAX_GROUP_PARTICIPANTS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"A group can have at most {settings.MAX_GROUP_PARTICIPANTS} members.")
    for mid in member_ids:
        member = await db.get(User, mid)
        if member is None or not member.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"User {mid} not found.")
        if await is_blocked_either(db, creator.id, mid):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"You can't add user {mid}.")
        if not await follows(db, mid, creator.id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"You can only add people who follow you (user {mid}).")

    conv = Conversation(is_group=True, name=name.strip() or None, created_by_id=creator.id,
                        last_activity_at=_now())
    db.add(conv)
    await db.flush()
    db.add(ConversationParticipant(
        conversation_id=conv.id, user_id=creator.id, role=ParticipantRole.ADMIN, accepted=True))
    for mid in member_ids:
        db.add(ConversationParticipant(conversation_id=conv.id, user_id=mid, accepted=True))
    await db.flush()
    return conv


# Requests

async def accept_request(db: AsyncSession, conv_id: int, user: User) -> None:
    p = await require_member(db, conv_id, user.id)
    p.accepted = True


async def decline_request(db: AsyncSession, conv_id: int, user: User) -> None:
    p = await require_member(db, conv_id, user.id)
    p.left_at = _now()  # leave the conversation; it's hidden from the user thereafter


# Group membership (admin)

async def add_members(db: AsyncSession, conv: Conversation, actor: User, user_ids: list[int]) -> None:
    active = len(await active_participants(db, conv.id))
    for uid in dict.fromkeys(user_ids):
        if uid == actor.id:
            continue
        member = await db.get(User, uid)
        if member is None or not member.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"User {uid} not found.")
        if await is_blocked_either(db, actor.id, uid):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"You can't add user {uid}.")
        # Someone who follows you is added outright; anyone else is invited, and the group
        # only appears for them once they accept - the same pending state a DM request uses.
        invited = not await follows(db, uid, actor.id)
        existing = await db.scalar(
            select(ConversationParticipant).where(
                ConversationParticipant.conversation_id == conv.id,
                ConversationParticipant.user_id == uid)
        )
        if existing is not None and existing.left_at is None:
            continue  # already a member
        active += 1
        if active > settings.MAX_GROUP_PARTICIPANTS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                f"A group can have at most {settings.MAX_GROUP_PARTICIPANTS} members.")
        if existing is not None:  # rejoining
            existing.left_at = None
            existing.role = ParticipantRole.MEMBER
            existing.accepted = not invited
        else:
            db.add(ConversationParticipant(
                conversation_id=conv.id, user_id=uid, accepted=not invited))


async def remove_member(db: AsyncSession, conv_id: int, user_id: int) -> None:
    p = await require_member(db, conv_id, user_id)
    p.left_at = _now()


async def promote_admin(db: AsyncSession, conv_id: int, user_id: int) -> None:
    p = await require_member(db, conv_id, user_id)
    p.role = ParticipantRole.ADMIN


# Sending

_SHARE_NOUNS = {
    "reviews": "a post", "users": "a profile", "projects": "an album", "songs": "a song",
    "artists": "an artist", "music_videos": "a music video",
    "performance_videos": "a performance", "events": "an event", "event_series": "a tour",
}


def message_preview(message: Message) -> str:
    if message.message_type == MessageType.TEXT:
        return (message.text or "")[:140]
    if message.message_type == MessageType.SHARE:
        return f"Shared {_SHARE_NOUNS.get(message.shared_content_type or '', 'something')}"
    return {MessageType.IMAGE: "📷 Photo", MessageType.VIDEO: "🎥 Video",
            MessageType.GIF: "GIF"}.get(message.message_type, "")


def media_resource_type(message_type: MessageType) -> str | None:
    if message_type == MessageType.IMAGE:
        return "image"
    if message_type == MessageType.VIDEO:
        return "video"
    return None  # text / gif have no Cloudinary asset


async def send_message(
    db: AsyncSession, conv: Conversation, sender: User, *,
    message_type: MessageType, text: str | None = None, media_url: str | None = None,
    public_id: str | None = None, width: int = 0, height: int = 0,
    shared_content_type: str | None = None, shared_object_id: int | None = None,
    replying_to_id: int | None = None, client_msg_id: str | None = None,
) -> tuple[Message, bool]:
    """Persist a message, bump the conversation, and adjust unread counts. Returns
    (message, created); created is False for an idempotent retry."""
    if client_msg_id:
        dup = await db.scalar(
            select(Message).where(
                Message.sender_id == sender.id, Message.client_msg_id == client_msg_id)
        )
        if dup is not None:
            return dup, False

    if message_type == MessageType.TEXT:
        if not text or not text.strip():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "A text message needs text.")
    elif message_type == MessageType.SHARE:
        if not shared_content_type or not shared_object_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "A share needs a shared entity.")
    elif media_url is None:
        # An empty string is legitimate for video: the clip is still transcoding and its URL is
        # filled in when the job lands. None means the caller resolved nothing at all.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A media message needs media.")
    if text and len(text) > settings.MESSAGE_TEXT_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Message too long.")

    if not conv.is_group:
        other = await db.scalar(
            select(ConversationParticipant.user_id).where(
                ConversationParticipant.conversation_id == conv.id,
                ConversationParticipant.user_id != sender.id,
            )
        )
        if other is not None and await is_blocked_either(db, sender.id, other):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't message this user.")

    message = Message(
        conversation_id=conv.id, sender_id=sender.id, message_type=message_type,
        text=text, media_url=media_url, public_id=public_id, width=width, height=height,
        shared_content_type=shared_content_type, shared_object_id=shared_object_id,
        replying_to_id=replying_to_id, client_msg_id=client_msg_id,
    )
    db.add(message)
    await db.flush()

    now = _now()
    conv.latest_message_id = message.id
    conv.latest_message_text = message_preview(message)
    conv.latest_message_time = now
    conv.latest_message_sender_id = sender.id
    conv.last_activity_at = now

    # sender has implicitly read their own message; everyone else gains an unread
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv.id,
               ConversationParticipant.user_id == sender.id)
        .values(last_read_message_id=message.id, last_delivered_message_id=message.id, unread_count=0)
    )
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv.id,
               ConversationParticipant.user_id != sender.id,
               ConversationParticipant.left_at.is_(None))
        .values(unread_count=ConversationParticipant.unread_count + 1)
    )
    return message, True


async def edit_message(db: AsyncSession, message: Message, user: User, text: str) -> None:
    if message.sender_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only edit your own messages.")
    if message.is_deleted or message.message_type != MessageType.TEXT:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This message can't be edited.")
    if not text.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A text message needs text.")
    if len(text) > settings.MESSAGE_TEXT_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Message too long.")
    message.text = text
    message.edited_at = _now()
    conv = await db.get(Conversation, message.conversation_id)
    if conv is not None and conv.latest_message_id == message.id:
        conv.latest_message_text = message_preview(message)


async def asset_is_shared(db: AsyncSession, public_id: str, excluding_message_id: int) -> bool:
    """Whether any other live message still points at this stored object.

    Forwarding and same-file dedup both make one object serve several messages, so deleting
    one message must not take the asset out from under the rest.
    """
    other = await db.scalar(
        select(Message.id).where(
            Message.public_id == public_id,
            Message.id != excluding_message_id,
            Message.is_deleted.is_(False),
        ).limit(1)
    )
    return other is not None


async def delete_message(db: AsyncSession, message: Message) -> tuple[str, str] | None:
    """Soft-delete (unsend / moderation takedown): scrub content, keep the row. Returns the
    (public_id, resource_type) of the stored asset the caller should delete, or None when the
    row had none or another message still references it."""
    resource_type = media_resource_type(message.message_type)
    to_destroy = (message.public_id, resource_type) if message.public_id and resource_type else None
    if to_destroy and await asset_is_shared(db, message.public_id, message.id):
        to_destroy = None  # forwarded or deduped elsewhere; the object is not ours to remove
    message.is_deleted = True
    message.text = None
    message.media_url = None
    message.public_id = None
    message.shared_content_type = None
    message.shared_object_id = None
    conv = await db.get(Conversation, message.conversation_id)
    if conv is not None and conv.latest_message_id == message.id:
        conv.latest_message_text = "Message deleted"
    return to_destroy


# Reactions

async def set_reaction(db: AsyncSession, message: Message, user: User, emoji: str) -> None:
    await db.execute(
        pg_insert(MessageReaction)
        .values(message_id=message.id, user_id=user.id, emoji=emoji)
        .on_conflict_do_update(index_elements=["message_id", "user_id"], set_={"emoji": emoji})
    )
    conv = await db.get(Conversation, message.conversation_id)
    if conv is not None:
        conv.last_activity_at = _now()
        conv.latest_message_text = f"Reacted {emoji}"
        conv.latest_message_sender_id = user.id


async def remove_reaction(db: AsyncSession, message: Message, user: User) -> None:
    await db.execute(
        delete(MessageReaction).where(
            MessageReaction.message_id == message.id, MessageReaction.user_id == user.id)
    )


# Receipts

async def mark_read(db: AsyncSession, conv_id: int, user: User, up_to_id: int) -> None:
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv_id,
               ConversationParticipant.user_id == user.id)
        .values(last_read_message_id=up_to_id, last_delivered_message_id=up_to_id, unread_count=0)
    )


async def mark_delivered(db: AsyncSession, conv_id: int, user: User, up_to_id: int) -> None:
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv_id,
               ConversationParticipant.user_id == user.id,
               func.coalesce(ConversationParticipant.last_delivered_message_id, 0) < up_to_id)
        .values(last_delivered_message_id=up_to_id)
    )


# Realtime delivery + push (call after commit)

async def _push_allowed(db: AsyncSession, user_id: int) -> bool:
    prefs = await db.get(UserSettings, user_id)
    return prefs is None or (prefs.notif_messages and prefs.push_enabled)


async def deliver(db: AsyncSession, conv: Conversation, event: dict, sender: User,
                  *, push_preview: str | None = None) -> None:
    """Publish a realtime event to every other active participant; push to those offline."""
    parts = await active_participants(db, conv.id)
    sender_name = sender.display_name or sender.username
    for p in parts:
        # A pending DM request is meant to reach the recipient - that is what they accept or
        # decline. A pending group invite is not: the invitee should not see the group's
        # traffic until they join.
        if conv.is_group and not p.accepted and p.user_id != sender.id:
            continue
        try:
            await realtime.publish(p.user_id, event)  # echo to the sender's other devices too
        except Exception:
            logger.warning("message realtime publish failed for user %s", p.user_id, exc_info=True)
        if p.user_id == sender.id:
            continue
        if push_preview is None or p.muted:
            continue
        if await realtime.get_presence(p.user_id) is not None:
            continue  # connected -> already delivered live
        if not await _push_allowed(db, p.user_id):
            continue
        title = conv.name or sender_name
        body = f"{sender_name}: {push_preview}" if conv.is_group else push_preview
        enqueue_push(p.user_id, title, body, {"type": "message", "conversation_id": str(conv.id)})
