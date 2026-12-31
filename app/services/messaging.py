"""Messaging core: conversations (DM + group), message requests, sends, edits, reactions,
receipts, and realtime delivery.

Delivery: after the DB write commits, `deliver` publishes the event to each recipient's
Redis channel (any instance with their socket pushes it) and sends an FCM push to recipients
who aren't connected (gated by mute + settings). Read/delivered receipts are per-participant
high-water marks, so group "seen by N" is a cheap count.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import realtime
from app.core.config import settings
from app.core.redis import mark_once, redis
from app.models.messaging import (
    Conversation, ConversationParticipant, Message, MessageReaction, MessageType, MessageView,
    ParticipantRole,
)
from app.models.user import User, UserSettings
from app.services.relationships import follows, is_blocked_either
from app.utils.links import gif_kind
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def is_muted(p: ConversationParticipant) -> bool:
    """Muted, and a timed mute hasn't run out."""
    return p.muted and (p.muted_until is None or p.muted_until > _now())


# Lookups

def clear_for(p: ConversationParticipant, conv: Conversation) -> None:
    """Delete for you: hide everything so far. The chat leaves the inbox until a new message."""
    p.cleared_up_to_message_id = conv.latest_message_id or 0
    p.unread_count = 0


def visible_to(p: ConversationParticipant):
    """Filter for the messages this participant may read: not cleared, and for someone who was
    removed from the group, nothing after that."""
    bounds = []
    if p.cleared_up_to_message_id is not None:
        bounds.append(Message.id > p.cleared_up_to_message_id)
    if p.removed_up_to_message_id is not None:
        bounds.append(Message.id <= p.removed_up_to_message_id)
    return and_(*bounds) if bounds else true()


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


async def require_reader(db: AsyncSession, conv_id: int, user_id: int,
                         message_id: int | None = None) -> ConversationParticipant:
    """A member, or someone an admin removed, who can still read the history up to then.
    [message_id] also checks that this message is part of what they can read."""
    p = await db.scalar(
        select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conv_id,
            ConversationParticipant.user_id == user_id,
            or_(ConversationParticipant.left_at.is_(None),
                ConversationParticipant.removed_up_to_message_id.is_not(None)),
        )
    )
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    if (message_id is not None and p.removed_up_to_message_id is not None
            and message_id > p.removed_up_to_message_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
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

    if await redis.exists(_declined_key(other_id, me.id)):
        # They declined my request recently. Hand back that conversation: I can still write
        # in it, they left it and receive nothing, and I am not told.
        declined = await _find_declined_dm(db, me.id, other_id)
        if declined is not None:
            return declined, False
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't message this user.")

    recipient_follows_me = await follows(db, other_id, me.id)
    if not recipient_follows_me:
        count = await redis.get(_requests_key(me.id))
        if count is not None and int(count) >= settings.DM_REQUESTS_PER_DAY:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "You've sent a lot of message requests today. Try again tomorrow.",
            )

    conv = Conversation(is_group=False, created_by_id=me.id, last_activity_at=_now())
    db.add(conv)
    await db.flush()
    db.add(ConversationParticipant(conversation_id=conv.id, user_id=me.id, accepted=True))
    db.add(ConversationParticipant(
        conversation_id=conv.id, user_id=other_id, accepted=recipient_follows_me))
    await db.flush()
    if not recipient_follows_me:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(_requests_key(me.id))
            pipe.expire(_requests_key(me.id), 86400, nx=True)
            await pipe.execute()
    return conv, True


def _requests_key(user_id: int) -> str:
    return f"dmrequests:{user_id}"


def _declined_key(decliner_id: int, sender_id: int) -> str:
    return f"dmdeclined:{decliner_id}:{sender_id}"


async def _find_declined_dm(db: AsyncSession, me_id: int, other_id: int) -> Conversation | None:
    """My newest 1:1 with `other` that I'm still in and they have left."""
    mine = select(ConversationParticipant.conversation_id).where(
        ConversationParticipant.user_id == me_id, ConversationParticipant.left_at.is_(None)
    )
    return await db.scalar(
        select(Conversation)
        .join(ConversationParticipant, ConversationParticipant.conversation_id == Conversation.id)
        .where(
            Conversation.is_group.is_(False),
            Conversation.id.in_(mine),
            ConversationParticipant.user_id == other_id,
            ConversationParticipant.left_at.is_not(None),
        )
        .order_by(Conversation.id.desc())
        .limit(1)
    )


async def create_group(db: AsyncSession, creator: User, name: str, member_ids: list[int]) -> tuple[Conversation, list[int], list[int]]:
    """A new group with [creator] as admin. Members who follow the creator join outright; the
    rest are invited (the group sits in their requests until they accept). Returns the group,
    the added and the invited user ids."""
    member_ids = [m for m in dict.fromkeys(member_ids) if m != creator.id]
    if not member_ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A group needs at least one other member.")
    if len(member_ids) + 1 > settings.MAX_GROUP_PARTICIPANTS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"A group can have at most {settings.MAX_GROUP_PARTICIPANTS} members.")

    conv = Conversation(is_group=True, name=name.strip() or None, created_by_id=creator.id,
                        last_activity_at=_now())
    db.add(conv)
    await db.flush()
    db.add(ConversationParticipant(
        conversation_id=conv.id, user_id=creator.id, role=ParticipantRole.ADMIN, accepted=True))
    added, invited = await add_members(db, conv, creator, member_ids)
    await db.flush()
    return conv, added, invited


# Requests

async def accept_request(db: AsyncSession, conv_id: int, user: User) -> None:
    p = await require_member(db, conv_id, user.id)
    p.accepted = True


async def decline_request(db: AsyncSession, conv_id: int, user: User) -> None:
    p = await require_member(db, conv_id, user.id)
    was_request = not p.accepted
    p.left_at = _now()  # leave the conversation; it's hidden from the user thereafter
    conv = await db.get(Conversation, conv_id)
    if was_request and conv is not None and not conv.is_group:
        # The same sender can't just open a new request (D7).
        others = [o for o in await active_participants(db, conv_id) if o.user_id != user.id]
        for o in others:
            await redis.set(
                _declined_key(user.id, o.user_id), 1,
                ex=settings.DM_DECLINE_COOLDOWN_DAYS * 86400,
            )


# Group membership (admin)

async def add_members(db: AsyncSession, conv: Conversation, actor: User, user_ids: list[int]) -> tuple[list[int], list[int]]:
    """Adds followers of [actor] outright and invites everyone else. Returns (added, invited)."""
    added: list[int] = []
    invitees: list[int] = []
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
            existing.removed_up_to_message_id = None
            existing.role = ParticipantRole.MEMBER
            existing.accepted = not invited
        else:
            db.add(ConversationParticipant(
                conversation_id=conv.id, user_id=uid, accepted=not invited))
        (invitees if invited else added).append(uid)
    return added, invitees


async def remove_member(db: AsyncSession, conv_id: int, user_id: int) -> int | None:
    """Returns who took over as admin, if this left the group without one."""
    p = await require_member(db, conv_id, user_id)
    p.left_at = _now()
    p.role = ParticipantRole.MEMBER
    await db.flush()
    return await ensure_an_admin(db, conv_id)


async def promote_admin(db: AsyncSession, conv_id: int, user_id: int) -> None:
    p = await require_member(db, conv_id, user_id)
    p.role = ParticipantRole.ADMIN


async def demote_admin(db: AsyncSession, conv_id: int, user_id: int) -> None:
    p = await require_member(db, conv_id, user_id)
    others = await db.scalar(
        select(func.count()).select_from(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conv_id,
            ConversationParticipant.left_at.is_(None),
            ConversationParticipant.role == ParticipantRole.ADMIN,
            ConversationParticipant.user_id != user_id,
        )
    )
    if not others:
        raise HTTPException(status.HTTP_409_CONFLICT, "A group needs at least one admin.")
    p.role = ParticipantRole.MEMBER


async def ensure_an_admin(db: AsyncSession, conv_id: int) -> int | None:
    """If the last admin left (or was removed), the longest-standing joined member takes over,
    so a group is never left with nobody able to manage it."""
    members = (await db.execute(
        select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conv_id,
            ConversationParticipant.left_at.is_(None),
        ).order_by(ConversationParticipant.joined_at, ConversationParticipant.user_id)
    )).scalars().all()
    if any(m.role == ParticipantRole.ADMIN for m in members):
        return None
    heir = next((m for m in members if m.accepted), None)
    if heir is None:
        return None
    heir.role = ParticipantRole.ADMIN
    return heir.user_id


# Sending

_SHARE_NOUNS = {
    "reviews": "a post", "users": "a profile", "projects": "an album", "songs": "a song",
    "artists": "an artist", "music_videos": "a music video",
    "performance_videos": "a performance", "events": "an event", "event_series": "a tour",
}


def _names(names: list[str]) -> str:
    if not names:
        return "someone"
    if len(names) == 1:
        return names[0]
    if len(names) <= 3:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return f"{names[0]}, {names[1]} and {len(names) - 2} others"


def system_text(event: dict) -> str:
    """The line a group event reads as, e.g. "Ana added Bob and Cara"."""
    actor = event.get("actor_name") or "Someone"
    targets = _names(event.get("target_names") or [])
    return {
        "created": f"{actor} created the group" + (f" \"{event['name']}\"" if event.get("name") else ""),
        "added": f"{actor} added {targets}",
        "invited": f"{actor} invited {targets}",
        "joined": f"{actor} joined",
        "left": f"{actor} left",
        "removed": f"{actor} removed {targets}",
        "promoted": f"{actor} made {targets} an admin",
        "demoted": f"{actor} removed {targets} as admin",
        "became_admin": f"{actor} is now an admin",
        "renamed": f"{actor} renamed the group to \"{event.get('name', '')}\"",
        "photo_changed": f"{actor} changed the group photo",
        "photo_removed": f"{actor} removed the group photo",
        "theme_changed": f"{actor} changed the chat theme",
        "theme_removed": f"{actor} removed the chat theme",
    }.get(event.get("action", ""), f"{actor} updated the group")


async def add_system_message(
    db: AsyncSession, conv: Conversation, actor: User, action: str,
    target_ids: list[int] | tuple = (), name: str | None = None,
) -> Message:
    """A group event line. It shows in the chat and the inbox preview, but it doesn't count as
    unread and isn't pushed: it's context, not something to be pinged about."""
    targets = [u for u in [await db.get(User, t) for t in target_ids] if u is not None]
    event = {
        "action": action,
        "actor_id": actor.id,
        "actor_name": actor.display_name or actor.username,
        "target_ids": [u.id for u in targets],
        "target_names": [u.display_name or u.username for u in targets],
    }
    if name:
        event["name"] = name
    message = Message(conversation_id=conv.id, sender_id=actor.id,
                      message_type=MessageType.SYSTEM, system_event=event)
    db.add(message)
    await db.flush()
    now = _now()
    conv.latest_message_id = message.id
    conv.latest_message_text = system_text(event)[:140]
    conv.latest_message_time = now
    conv.latest_message_sender_id = actor.id
    conv.last_activity_at = now
    return message


async def use_view(db: AsyncSession, message: Message, user_id: int) -> int:
    """Count one opening of a view-limited message by [user_id]; returns the views left after
    it. Refuses once they're used up. The row is locked so two quick taps can't both pass."""
    row = await db.scalar(
        select(MessageView).where(MessageView.message_id == message.id, MessageView.user_id == user_id)
        .with_for_update()
    )
    used = row.views if row is not None else 0
    if used >= (message.view_limit or 0):
        raise HTTPException(status.HTTP_410_GONE, "You've already viewed this.")
    if row is None:
        db.add(MessageView(message_id=message.id, user_id=user_id, views=1))
    else:
        row.views = used + 1
        row.last_viewed_at = _now()
    return (message.view_limit or 0) - (used + 1)


# Inbox preview of a chat whose latest message was deleted.
DELETED_PREVIEW = "Message deleted"


def message_preview(message: Message) -> str:
    if message.view_limit is not None:
        kind = "🎥 Video" if message.message_type == MessageType.VIDEO else "📷 Photo"
        return f"{kind} · view {'once' if message.view_limit == 1 else 'twice'}"
    if message.message_type == MessageType.SYSTEM:
        return system_text(message.system_event or {})[:140]
    if message.message_type == MessageType.TEXT:
        return (message.text or "")[:140]
    if message.message_type == MessageType.SHARE:
        return f"Shared {_SHARE_NOUNS.get(message.shared_content_type or '', 'something')}"
    if message.message_type == MessageType.GIF:
        return {"sticker": "Sticker", "clip": "Clip", "meme": "Meme"}.get(gif_kind(message.gif_id), "GIF")
    return {MessageType.IMAGE: "📷 Photo", MessageType.VIDEO: "🎥 Video",
            MessageType.AUDIO: "🎤 Voice message"}.get(message.message_type, "")


def media_resource_type(message_type: MessageType) -> str | None:
    if message_type == MessageType.IMAGE:
        return "image"
    if message_type == MessageType.VIDEO:
        return "video"
    if message_type == MessageType.AUDIO:
        return "audio"
    return None  # text / gif have no stored asset


async def send_message(
    db: AsyncSession, conv: Conversation, sender: User, *,
    message_type: MessageType, text: str | None = None, media_url: str | None = None,
    public_id: str | None = None, width: int = 0, height: int = 0,
    shared_content_type: str | None = None, shared_object_id: int | None = None,
    replying_to_id: int | None = None, client_msg_id: str | None = None,
    forwarded: bool = False, duration_ms: int | None = None, gif_id: str | None = None,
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
        replying_to_id=replying_to_id, client_msg_id=client_msg_id, forwarded=forwarded,
        duration_ms=duration_ms, gif_id=gif_id,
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
    if _now() - message.time > timedelta(minutes=settings.MESSAGE_EDIT_WINDOW_MINUTES):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            f"Messages can only be edited for {settings.MESSAGE_EDIT_WINDOW_MINUTES} minutes after sending.")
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
    message.poster_url = None
    message.gif_id = None
    message.shared_content_type = None
    message.shared_object_id = None
    conv = await db.get(Conversation, message.conversation_id)
    if conv is not None and conv.latest_message_id == message.id:
        conv.latest_message_text = DELETED_PREVIEW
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

def _capped(conv_id: int, up_to_id: int):
    """A receipt can't claim a message that doesn't exist yet: the client names the id, and
    an inflated one would show everything sent later as already seen."""
    latest = select(func.coalesce(Conversation.latest_message_id, 0)).where(
        Conversation.id == conv_id).scalar_subquery()
    return func.least(up_to_id, latest)


async def mark_read(db: AsyncSession, conv_id: int, user: User, up_to_id: int) -> None:
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv_id,
               ConversationParticipant.user_id == user.id)
        .values(last_read_message_id=_capped(conv_id, up_to_id),
                last_delivered_message_id=_capped(conv_id, up_to_id), unread_count=0)
    )


async def mark_delivered(db: AsyncSession, conv_id: int, user: User, up_to_id: int) -> None:
    await db.execute(
        update(ConversationParticipant)
        .where(ConversationParticipant.conversation_id == conv_id,
               ConversationParticipant.user_id == user.id,
               func.coalesce(ConversationParticipant.last_delivered_message_id, 0) < up_to_id)
        .values(last_delivered_message_id=_capped(conv_id, up_to_id))
    )


# Realtime delivery + push (call after commit)

async def _push_refusers(db: AsyncSession, user_ids: list[int]) -> set[int]:
    """Those of [user_ids] who turned message pushes (or all pushes) off. No row = defaults = on."""
    rows = await db.execute(
        select(UserSettings.user_id).where(
            UserSettings.user_id.in_(user_ids),
            or_(UserSettings.notif_messages.is_(False), UserSettings.push_enabled.is_(False)),
        )
    )
    return set(rows.scalars().all())


async def deliver(db: AsyncSession, conv: Conversation, event: dict, sender: User,
                  *, push_preview: str | None = None) -> None:
    """Publish a realtime event to every other active participant; push to those offline.

    Batched: one Redis round trip to publish, one for presence, one query for push settings.
    Per participant it was three round trips each, inside the sender's request, which is
    seconds for a full group."""
    # A pending DM request is meant to reach the recipient - that is what they accept or
    # decline. A pending group invite is not: the invitee should not see the group's
    # traffic until they join.
    parts = [
        p for p in await active_participants(db, conv.id)
        if not (conv.is_group and not p.accepted and p.user_id != sender.id)
    ]
    # The message is already committed when this runs, so a failure from here on must not
    # reach the sender as an error: that made clients retry messages that had been sent.
    try:
        # includes the sender: echo to their other devices too
        await realtime.publish_many([p.user_id for p in parts], event)
    except Exception:
        logger.warning("message realtime publish failed for conversation %s", conv.id, exc_info=True)
    if push_preview is None:
        return
    targets = [p.user_id for p in parts if p.user_id != sender.id and not is_muted(p)]
    if not targets:
        return
    try:
        online = await realtime.online_among(targets)  # connected -> already delivered live
        offline = [uid for uid in targets if uid not in online]
        if not offline:
            return
        # A savepoint, so a failed read rolls back only itself and the session (and the
        # caller's loaded objects) stay usable.
        async with db.begin_nested():
            refusers = await _push_refusers(db, offline)
        sender_name = sender.display_name or sender.username
        title = conv.name or sender_name
        body = f"{sender_name}: {push_preview}" if conv.is_group else push_preview
        # A request the recipient hasn't accepted pushes once, without the text (D7): a
        # stranger can't buzz someone's phone with every message, or put words on their lock screen.
        pending = {p.user_id for p in parts if not conv.is_group and not p.accepted}
        for uid in offline:
            if uid in refusers:
                continue
            if uid in pending:
                if await mark_once(f"dmrequestpush:{conv.id}:{uid}", settings.DM_DECLINE_COOLDOWN_DAYS * 86400):
                    enqueue_push(uid, sender_name, "wants to send you a message",
                                 {"type": "message", "conversation_id": str(conv.id)})
                continue
            enqueue_push(uid, title, body, {"type": "message", "conversation_id": str(conv.id)})
    except Exception:
        logger.warning("message push failed for conversation %s", conv.id, exc_info=True)
