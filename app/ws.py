"""WebSocket endpoint + cross-instance connection manager.

A single endpoint `/ws` carries all realtime traffic, authorised by the access JWT in an
`Authorization: Bearer` header on the handshake (`?token=` is still read for app builds from
before 2026-11; a URL ends up in access logs, a header does not). Each instance keeps
an in-memory `user_id -> {sockets}` registry and subscribes to that user's Redis channel; any
instance can publish to `chan:user:{id}` and the holding instance pushes to the live sockets.
Inbound frames: send / typing / read / delivered / focus / ping.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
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
from app.services.sessions import EV_SESSION_REVOKED, access_token_revoked

logger = logging.getLogger(__name__)
router = APIRouter()


# A socket that cannot take a frame within this long is dead weight: drop it.
_SEND_TIMEOUT_SEC = 10
# Frames waiting for one slow socket; past this it is closed instead of buffering forever.
_OUTBOX_MAX = 256
# Inbound frames one socket may send per window (the app sends a ping every 15s plus
# typing/read/delivered frames; this is far above honest use).
_FRAME_WINDOW_SEC = 10
_FRAME_WINDOW_MAX = 100
_FOCUS_MAX_LEN = 64


class Connection:
    """One live socket and its outbox. Frames are written by a single task per socket, so a
    slow phone delays only itself and never the instance-wide subscriber loop."""

    def __init__(self, ws: WebSocket, family: str | None = None, issued_at: int = 0) -> None:
        self.ws = ws
        # which sign-in opened it, so a revocation can close exactly its sockets
        self.family = family
        self.issued_at = issued_at
        self.outbox: asyncio.Queue = asyncio.Queue(maxsize=_OUTBOX_MAX)
        self._writer: asyncio.Task | None = None

    def start(self) -> None:
        self._writer = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        try:
            while True:
                payload = await self.outbox.get()
                await asyncio.wait_for(self.ws.send_json(payload), _SEND_TIMEOUT_SEC)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._close()

    async def _close(self) -> None:
        try:
            await self.ws.close(code=1011)
        except Exception:
            pass

    async def close_revoked(self) -> None:
        # 4401 = the app's "token no longer valid": it refreshes, or signs out if it cannot
        try:
            await self.ws.close(code=4401)
        except Exception:
            pass

    def offer(self, payload: dict) -> bool:
        """Queue a frame; False (and the socket is closed) if its outbox is full."""
        try:
            self.outbox.put_nowait(payload)
            return True
        except asyncio.QueueFull:
            self.stop()
            asyncio.create_task(self._close())
            return False

    def stop(self) -> None:
        if self._writer:
            self._writer.cancel()


class ConnectionManager:
    def __init__(self) -> None:
        self.local: dict[int, set[Connection]] = defaultdict(set)
        self.pubsub = None
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())

    async def stop(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.pubsub:
            await self.pubsub.aclose()

    async def _subscribe_all(self) -> None:
        """Open a subscriber and (re)join every channel this instance has sockets for."""
        async with self._lock:
            self.pubsub = redis.pubsub()
            # The control channel keeps the connection subscribed with no users online.
            await self.pubsub.subscribe(
                "chan:__control__", *[realtime.user_channel(uid) for uid in self.local]
            )

    async def _read_loop(self) -> None:
        # Without the outer loop a dropped Redis connection ended this task for good, and
        # the instance kept its sockets open while delivering nothing.
        while True:
            try:
                await self._subscribe_all()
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
                    self._push_local(uid, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("realtime subscriber failed; resubscribing")
            stale, self.pubsub = self.pubsub, None
            try:
                if stale is not None:
                    await stale.aclose()
            except Exception:
                pass
            await asyncio.sleep(1)

    def _push_local(self, uid: int, payload: dict) -> None:
        if payload.get("type") == EV_SESSION_REVOKED:
            self._close_revoked(uid, payload)
            return
        for conn in list(self.local.get(uid, ())):
            if not conn.offer(payload):
                self.local[uid].discard(conn)

    def _close_revoked(self, uid: int, payload: dict) -> None:
        before, family = payload.get("before"), payload.get("family")
        for conn in list(self.local.get(uid, ())):
            if (before is not None and conn.issued_at < int(before)) or (
                family is not None and conn.family == family
            ):
                self.local[uid].discard(conn)
                conn.stop()
                asyncio.create_task(conn.close_revoked())

    async def connect(
        self, uid: int, ws: WebSocket, family: str | None = None, issued_at: int = 0
    ) -> Connection:
        await ws.accept()
        conn = Connection(ws, family, issued_at)
        conn.start()
        async with self._lock:
            first = not self.local[uid]
            self.local[uid].add(conn)
            if first and self.pubsub is not None:
                await self.pubsub.subscribe(realtime.user_channel(uid))
        return conn

    async def disconnect(self, uid: int, conn: Connection) -> None:
        conn.stop()
        async with self._lock:
            self.local[uid].discard(conn)
            if not self.local[uid]:
                self.local.pop(uid, None)
                if self.pubsub is not None:
                    await self.pubsub.unsubscribe(realtime.user_channel(uid))


manager = ConnectionManager()


def _authenticate(token: str | None) -> tuple[int, float, dict] | None:
    """(user id, token expiry as a unix time, claims) for a valid access token."""
    if not token:
        return None
    try:
        payload = decode_token(token)
        if payload.get("type") != "access":
            return None
        return int(payload["sub"]), float(payload["exp"]), payload
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None


async def _broadcast(db, conv_id: int, event: dict, exclude: int) -> None:
    from app.services import messaging as svc
    await realtime.publish_many(
        [p.user_id for p in await svc.active_participants(db, conv_id) if p.user_id != exclude],
        event,
    )


async def _handle(uid: int, frame: dict) -> None:
    """Process one inbound WS frame in its own DB session."""
    from app.api.messaging import process_send
    from app.services import messaging as svc

    kind = frame.get("type")
    if kind == "focus":
        await realtime.set_presence(uid, _focus(frame))
        return
    conv_id = frame.get("conversation_id")
    if kind not in ("send", "typing", "read", "delivered") or type(conv_id) is not int:
        return

    async with async_session_factory() as db:
        user = await db.get(User, uid)
        if user is None or not user.is_active or user.is_suspended:
            return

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
            up_to = min(int(frame.get("up_to_message_id") or 0), 2**62)
            if up_to > 0 and await svc.get_participant(db, conv_id, uid) is not None:
                await svc.mark_read(db, conv_id, user, up_to)
                await db.commit()
                await _broadcast(db, conv_id, {
                    "type": realtime.EV_READ, "conversation_id": conv_id,
                    "user_id": uid, "last_read_message_id": up_to,
                }, exclude=uid)
        elif kind == "delivered":
            up_to = min(int(frame.get("up_to_message_id") or 0), 2**62)
            if up_to > 0 and await svc.get_participant(db, conv_id, uid) is not None:
                await svc.mark_delivered(db, conv_id, user, up_to)
                await db.commit()
                await _broadcast(db, conv_id, {
                    "type": realtime.EV_READ, "conversation_id": conv_id,
                    "user_id": uid, "last_delivered_message_id": up_to,
                }, exclude=uid)


def _focus(frame: dict) -> str:
    return str(frame.get("focus") or "app")[:_FOCUS_MAX_LEN]


def _handshake_token(websocket: WebSocket) -> str | None:
    """The access token from the handshake's Authorization header, else the legacy query."""
    header = websocket.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return websocket.query_params.get("token")


@router.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    auth = _authenticate(_handshake_token(websocket))
    if auth is None:
        await websocket.close(code=1008)
        return
    uid, expires_at, claims = auth
    async with async_session_factory() as db:
        user = await db.get(User, uid)
        if user is None or not user.is_active or user.is_suspended:
            await websocket.close(code=1008)
            return
        if access_token_revoked(user, claims):
            await websocket.close(code=4401)
            return
    conn = await manager.connect(
        uid, websocket, claims.get("fam"), int(claims.get("iat") or 0)
    )
    await realtime.set_presence(uid, "app")
    window_start, window_frames = time.monotonic(), 0
    try:
        while True:
            try:
                frame = await websocket.receive_json()
            except ValueError:
                await websocket.close(code=1003)
                break
            # The socket was authorised by a 30-minute token. Ending it when that token
            # does makes the app reconnect with a fresh one, so a logout-everywhere, a
            # suspension or a deletion reaches open sockets instead of never.
            if time.time() >= expires_at:
                await websocket.close(code=4401)
                break
            now = time.monotonic()
            if now - window_start >= _FRAME_WINDOW_SEC:
                window_start, window_frames = now, 0
            window_frames += 1
            if window_frames > _FRAME_WINDOW_MAX:
                await websocket.close(code=1008)
                break
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "ping":
                await realtime.set_presence(uid, _focus(frame))
                conn.offer({"type": "pong"})
                continue
            try:
                await _handle(uid, frame)
            except Exception:  # one bad frame shouldn't drop the socket
                logger.exception("ws frame handling failed for user %s", uid)
                conn.offer({"type": "error", "detail": "Could not process that."})
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(uid, conn)
        if not manager.local.get(uid):
            await realtime.clear_presence(uid)
