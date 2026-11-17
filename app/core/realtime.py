"""Cross-instance realtime channel layer + presence, over the shared Redis.

Each connected user has a pub/sub channel `chan:user:{id}`. Any app instance publishes an
event to a recipient's channel; whichever instance(s) hold that user's WebSocket(s) receive
it (the ConnectionManager subscribes per connected user) and push to the live sockets.

Presence (`presence:{id}`) is a short-TTL key the client keeps alive via heartbeats; its
existence means "connected + foreground" (used to decide WS delivery vs FCM push), and its
value is the current focus (e.g. `conversation:42` / `inbox`) for client-side routing.
"""
from __future__ import annotations

import json
from datetime import date, datetime

from app.core.config import settings
from app.core.redis import redis

# Event types carried on a user channel; the client routes by `type`.
EV_MESSAGE = "message"
EV_MESSAGE_EDITED = "message_edited"
EV_MESSAGE_DELETED = "message_deleted"
EV_REACTION = "reaction"
EV_TYPING = "typing"
EV_READ = "read"
EV_CONVERSATION = "conversation"        # inbox row upsert / bump
EV_CONVERSATION_UPDATE = "conversation_update"  # name/picture/members changed
EV_NOTIFICATION = "notification"  # like/reply/repost/follow/mention, for the in-app banner


def user_channel(user_id: int) -> str:
    return f"chan:user:{user_id}"


def user_from_channel(channel: str) -> int | None:
    prefix = "chan:user:"
    if channel.startswith(prefix):
        try:
            return int(channel[len(prefix):])
        except ValueError:
            return None
    return None


def _presence_key(user_id: int) -> str:
    return f"presence:{user_id}"


def _json_default(value):
    # ISO-8601 with a "T", matching the REST responses. str() gives "2026-09-27 19:11:42+00:00",
    # which strict ISO parsers (the app's) reject.
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


async def publish(user_id: int, event: dict) -> None:
    """Send an event to a user's channel (delivered to all their live sockets, any instance)."""
    await redis.publish(user_channel(user_id), json.dumps(event, default=_json_default))


async def publish_many(user_ids, event: dict) -> None:
    """One round trip for the lot: a 250-member group message was 250 awaited publishes."""
    user_ids = list(user_ids)
    if not user_ids:
        return
    data = json.dumps(event, default=_json_default)
    async with redis.pipeline(transaction=False) as pipe:
        for uid in user_ids:
            pipe.publish(user_channel(uid), data)
        await pipe.execute()


async def set_presence(user_id: int, focus: str = "app") -> None:
    """(Re)assert the user is connected and on `focus`; expires unless heartbeated."""
    await redis.set(_presence_key(user_id), focus or "app", ex=settings.PRESENCE_TTL_SEC)


async def clear_presence(user_id: int) -> None:
    await redis.delete(_presence_key(user_id))


async def online_among(user_ids) -> set[int]:
    """Which of these users are connected, in one round trip."""
    user_ids = list(user_ids)
    if not user_ids:
        return set()
    async with redis.pipeline(transaction=False) as pipe:
        for uid in user_ids:
            pipe.exists(_presence_key(uid))
        flags = await pipe.execute()
    return {uid for uid, on in zip(user_ids, flags) if on}


async def get_presence(user_id: int) -> str | None:
    return await redis.get(_presence_key(user_id))
