"""Serialize messages and conversation rows to plain dicts, shared by the REST endpoints
(validated into response models) and the WS events (published as-is). Batched: one query
per relationship, no N+1."""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.messaging import (
    Conversation, ConversationParticipant, Message, MessageReaction, MessageType, MessageView,
)
from app.models.user import User
from app.services.messaging import is_muted
from app.services.profile_colors import effective_theme_colors
from app.services.share import hydrate_shared
from app.utils.colors import COLOR_FIELDS


# Inbox preview of a group the viewer was removed from.
REMOVED_PREVIEW = "You were removed from this group"


def _reply_preview(reply: Message | None) -> dict | None:
    if reply is None:
        return None
    return {
        "id": reply.id, "sender_id": reply.sender_id, "type": reply.message_type.value,
        "text": None if reply.is_deleted else (reply.text or ""), "is_deleted": reply.is_deleted,
        "gif_id": None if reply.is_deleted else reply.gif_id,
    }


def _message_dict(m: Message, reactions: list[dict], reply: Message | None, shared: dict | None,
                  views: dict[int, int] | None = None) -> dict:
    deleted = m.is_deleted
    # A view-limited photo/video never carries its URL in a list or event: each recipient
    # gets it from POST /messages/{id}/view, which counts the view.
    hidden = deleted or m.view_limit is not None
    return {
        "id": m.id, "conversation_id": m.conversation_id, "sender_id": m.sender_id,
        "type": m.message_type.value,
        "text": None if deleted else m.text,
        "media_url": None if hidden else m.media_url,
        "poster_url": None if hidden else m.poster_url,
        "gif_id": None if hidden else m.gif_id,
        "view_limit": m.view_limit,
        # recipient user id -> times opened, so the sender sees "Opened" and a recipient what's left
        "views": {str(uid): n for uid, n in (views or {}).items()},
        "width": m.width, "height": m.height, "duration_ms": m.duration_ms,
        "time": m.time, "edited_at": m.edited_at, "is_deleted": deleted,
        "replying_to_id": m.replying_to_id, "reply_preview": _reply_preview(reply),
        "shared": shared,
        "client_msg_id": m.client_msg_id, "reactions": reactions,
        "forwarded": m.forwarded,
        "system": m.system_event if m.message_type == MessageType.SYSTEM else None,
    }


async def _shared_by_message(db: AsyncSession, messages: list[Message]) -> dict[int, dict]:
    """Compact preview cards for SHARE messages, keyed by message id. A reference whose
    target is gone yields an `available: False` placeholder."""
    shares = [m for m in messages
              if m.message_type == MessageType.SHARE and not m.is_deleted and m.shared_object_id]
    if not shares:
        return {}
    previews = await hydrate_shared(db, [(m.shared_content_type, m.shared_object_id) for m in shares])
    out: dict[int, dict] = {}
    for m in shares:
        key = (m.shared_content_type, m.shared_object_id)
        out[m.id] = previews.get(key) or {
            "content_type": m.shared_content_type, "object_id": m.shared_object_id, "available": False,
        }
    return out


async def serialize_messages(db: AsyncSession, messages: list[Message]) -> list[dict]:
    ids = [m.id for m in messages]
    reactions: dict[int, list[dict]] = defaultdict(list)
    if ids:
        for r in (await db.execute(
            select(MessageReaction).where(MessageReaction.message_id.in_(ids))
        )).scalars():
            reactions[r.message_id].append({"user_id": r.user_id, "emoji": r.emoji})
    reply_ids = [m.replying_to_id for m in messages if m.replying_to_id]
    replies: dict[int, Message] = {}
    if reply_ids:
        replies = {rm.id: rm for rm in (await db.execute(
            select(Message).where(Message.id.in_(reply_ids))
        )).scalars()}
    shared = await _shared_by_message(db, messages)
    limited = [m.id for m in messages if m.view_limit is not None]
    views: dict[int, dict[int, int]] = defaultdict(dict)
    if limited:
        for v in (await db.execute(
            select(MessageView).where(MessageView.message_id.in_(limited))
        )).scalars():
            views[v.message_id][v.user_id] = v.views
    return [
        _message_dict(m, reactions.get(m.id, []), replies.get(m.replying_to_id), shared.get(m.id),
                      views.get(m.id))
        for m in messages
    ]


async def serialize_message(db: AsyncSession, message: Message) -> dict:
    return (await serialize_messages(db, [message]))[0]


def _user_mini(u: User | None) -> dict | None:
    if u is None:
        return None
    return {"id": u.id, "username": u.username, "display_name": u.display_name,
            "profile_picture": u.profile_picture, "subscription_tier": u.subscription_tier.value}


async def serialize_conversations(
    db: AsyncSession, rows: list[tuple[ConversationParticipant, Conversation]], viewer_id: int
) -> list[dict]:
    """rows = (my participant, conversation). For DMs the title/avatar come from the other
    member; group rows carry name/picture and a member count."""
    convs = [c for _, c in rows]
    dm_ids = [c.id for c in convs if not c.is_group]
    others: dict[int, User] = {}
    if dm_ids:
        for cid, u in (await db.execute(
            select(ConversationParticipant.conversation_id, User)
            .join(User, User.id == ConversationParticipant.user_id)
            .where(ConversationParticipant.conversation_id.in_(dm_ids),
                   ConversationParticipant.user_id != viewer_id,
                   ConversationParticipant.left_at.is_(None))
        )).all():
            others.setdefault(cid, u)
    group_ids = [c.id for c in convs if c.is_group]
    counts: dict[int, int] = {}
    if group_ids:
        for cid, n in (await db.execute(
            select(ConversationParticipant.conversation_id, func.count())
            .where(ConversationParticipant.conversation_id.in_(group_ids),
                   ConversationParticipant.left_at.is_(None))
            .group_by(ConversationParticipant.conversation_id)
        )).all():
            counts[cid] = n
    out = []
    for me, c in rows:
        # Removed by an admin: nothing about the group after that point.
        removed = me.removed_up_to_message_id is not None
        other = others.get(c.id) if not c.is_group else None
        # Group bubbles are themed by the group picture's colors (on the conversation);
        # DM bubbles by the other user's effective palette.
        if c.is_group:
            colors = {f: getattr(c, f) for f in COLOR_FIELDS}
        elif other is not None:
            colors = effective_theme_colors(other)
        else:
            colors = {f: "" for f in COLOR_FIELDS}
        out.append({
            "id": c.id, "is_group": c.is_group,
            "name": c.name if c.is_group else (other.display_name or other.username if other else None),
            "picture": c.picture,
            **colors,
            "other_user": _user_mini(other) if not c.is_group else None,
            "member_count": (None if removed else counts.get(c.id)) if c.is_group else 2,
            "latest_message_id": me.removed_up_to_message_id if removed else c.latest_message_id,
            "latest_message_text": REMOVED_PREVIEW if removed else c.latest_message_text,
            "latest_message_sender_id": None if removed else c.latest_message_sender_id,
            "latest_message_time": me.left_at if removed else c.latest_message_time,
            "last_activity_at": me.left_at if removed else c.last_activity_at,
            "unread_count": me.unread_count, "muted": is_muted(me),
            "muted_until": me.muted_until if is_muted(me) else None,
            "accepted": me.accepted, "role": me.role.value, "removed": removed,
        })
    return out
