"""WebSocket endpoint + cross-instance connection manager.

A single endpoint `/ws?token=<access-jwt>` carries all realtime traffic. Each instance keeps
an in-memory `user_id -> {sockets}` registry and subscribes to that user's Redis channel; any
instance can publish to `chan:user:{id}` and the holding instance pushes to the live sockets.
Inbound frames: send / typing / read / delivered / focus / ping.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict

import jwt
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core import realtime
from app.core.database import async_session_factory
from app.core.redis import redis
from app.core.security import decode_token
from app.models.messaging import Conversation
from app.models.user import User
from app.schemas.messaging import SendMessageRequest

logger = logging.getLogger(__name__)
router = APIRouter()


class ConnectionManager:
    def __init__(self) -> None:
        self.local: dict[int, set[WebSocket]] = defaultdict(set)
        self.pubsub = None
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self.pubsub = redis.pubsub()
        await self.pubsub.subscribe("chan:__control__")  # keep the pubsub connection alive
        self._reader = asyncio.create_task(self._read_loop())

    async def stop(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.pubsub:
            await self.pubsub.aclose()

    async def _read_loop(self) -> None:
        async for msg in self.pubsub.listen():
            if msg.get("type") != "message":
                continue
            uid = realtime.user_from_channel(msg.get("channel", ""))
            if uid is None:
                continue
            try:
                payload = json.loads(msg["data"])
            except (ValueError, TypeError):
                continue
            await self._push_local(uid, payload)

    async def _push_local(self, uid: int, payload: dict) -> None:
        for ws in list(self.local.get(uid, ())):
            try:
                await ws.send_json(payload)
            except Exception:
                self.local[uid].discard(ws)

    async def connect(self, uid: int, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            first = not self.local[uid]
            self.local[uid].add(ws)
            if first and self.pubsub is not None:
                await self.pubsub.subscribe(realtime.user_channel(uid))

    async def disconnect(self, uid: int, ws: WebSocket) -> None:
        async with self._lock:
            self.local[uid].discard(ws)
            if not self.local[uid]:
                self.local.pop(uid, None)
                if self.pubsub is not None:
                    await self.pubsub.unsubscribe(realtime.user_channel(uid))


manager = ConnectionManager()


def _authenticate(token: str | None) -> int | None:
    if not token:
        return None
    try:
        payload = decode_token(token)
        if payload.get("type") != "access":
            return None
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


async def _broadcast(db, conv_id: int, event: dict, exclude: int) -> None:
    from app.services import messaging as svc
    for p in await svc.active_participants(db, conv_id):
        if p.user_id != exclude:
            await realtime.publish(p.user_id, event)


async def _handle(uid: int, frame: dict) -> None:
    """Process one inbound WS frame in its own DB session."""
    from app.api.messaging import process_send
    from app.services import messaging as svc

    kind = frame.get("type")
    if kind == "focus":
        await realtime.set_presence(uid, frame.get("focus") or "app")
        return

    async with async_session_factory() as db:
        user = await db.get(User, uid)
        if user is None or not user.is_active:
            return
        conv_id = frame.get("conversation_id")

        if kind == "send":
            conv = await db.get(Conversation, conv_id)
            if conv is None or await svc.get_participant(db, conv_id, uid) is None:
                return
            await process_send(db, conv, user, SendMessageRequest(**frame.get("message", {})))
        elif kind == "typing":
            if await svc.get_participant(db, conv_id, uid) is not None:
                await _broadcast(db, conv_id, {
                    "type": realtime.EV_TYPING, "conversation_id": conv_id,
                    "user_id": uid, "is_typing": bool(frame.get("is_typing")),
                }, exclude=uid)
        elif kind == "read":
            up_to = int(frame.get("up_to_message_id") or 0)
            if up_to and await svc.get_participant(db, conv_id, uid) is not None:
                await svc.mark_read(db, conv_id, user, up_to)
                await db.commit()
                await _broadcast(db, conv_id, {
                    "type": realtime.EV_READ, "conversation_id": conv_id,
                    "user_id": uid, "last_read_message_id": up_to,
                }, exclude=uid)
        elif kind == "delivered":
            up_to = int(frame.get("up_to_message_id") or 0)
            if up_to and await svc.get_participant(db, conv_id, uid) is not None:
                await svc.mark_delivered(db, conv_id, user, up_to)
                await db.commit()
                await _broadcast(db, conv_id, {
                    "type": realtime.EV_READ, "conversation_id": conv_id,
                    "user_id": uid, "last_delivered_message_id": up_to,
                }, exclude=uid)


@router.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    uid = _authenticate(websocket.query_params.get("token"))
    if uid is None:
        await websocket.close(code=1008)
        return
    async with async_session_factory() as db:
        user = await db.get(User, uid)
        if user is None or not user.is_active or user.is_suspended:
            await websocket.close(code=1008)
            return
    await manager.connect(uid, websocket)
    await realtime.set_presence(uid, "app")
    try:
        while True:
            frame = await websocket.receive_json()
            if frame.get("type") == "ping":
                await realtime.set_presence(uid, frame.get("focus") or "app")
                await websocket.send_json({"type": "pong"})
                continue
            try:
                await _handle(uid, frame)
            except Exception:  # one bad frame shouldn't drop the socket
                logger.exception("ws frame handling failed for user %s", uid)
                await websocket.send_json({"type": "error", "detail": "Could not process that."})
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(uid, websocket)
        if not manager.local.get(uid):
            await realtime.clear_presence(uid)
