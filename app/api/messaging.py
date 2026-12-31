"""Messaging REST surface: inbox, requests, history, sending, reactions, receipts, and
group management. Real-time sends also come over the WebSocket (app/ws.py), which reuses
`process_send` / `dispatch_message` here so both paths persist + fan out identically."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.auth import get_current_user
from app.core import realtime
from app.core.config import settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations import cf_signing, s3_media
from app.utils.links import extract_urls, gif_kind
from app.workers.notification_tasks import enqueue_push
from app.services import media_uploads
from app.models.messaging import (
    Conversation, ConversationParticipant, Message, MessageType, ParticipantRole,
)
from app.models.user import User, UserBlock
from app.schemas.messaging import (
    ForwardManyRequest, ForwardRequest, ViewMediaResponse,
    LinksResponse,
    SharedLink,
    MediaAccessResponse,
    AddMembersRequest, ConversationDetail, ConversationsResponse,
    CreateGroupRequest, EditMessageRequest, MarkReadRequest, MediaUploadRequest, MuteRequest,
    MessageHistoryResponse, MessageResponse, ParticipantOut, ReactionRequest,
    SendMessageRequest, ShareRequest, ShareResponse, ShareResult, StartDMRequest,
    ThemeColorsRequest, UpdateGroupRequest, UserMini,
)
from app.schemas.profile import ConfirmImageRequest, ImageUploadRequest, ImageUploadTicket
from app.services import messaging as svc
from app.services import messaging_serialize as ser
from app.services import share as share_svc
from app.services import video_jobs
from app.services.relationships import is_blocked_either

logger = logging.getLogger(__name__)

router = APIRouter(tags=["messaging"])


# Shared send pipeline (used by REST + WS)

async def _resolve_media(db: AsyncSession, conv: Conversation, sender: User, body: SendMessageRequest) -> dict:
    """Turn a send request into the message's stored fields, reading the media back from
    storage rather than trusting the client. DMs are not NSFW-scanned, only reportable."""
    mtype = MessageType(body.type)
    if mtype == MessageType.TEXT:
        return {"message_type": mtype, "text": body.text}
    if mtype == MessageType.GIF:
        if not body.gif_url:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "A GIF message needs gif_url.")
        return {"message_type": mtype, "media_url": body.gif_url, "gif_id": body.gif_id,
                "poster_url": body.gif_still_url if gif_kind(body.gif_id) == "clip" else None,
                "width": body.width, "height": body.height}
    if mtype == MessageType.VIDEO and body.video_job is not None:
        # Already transcoded (POST /videos): goes out playable, with its poster and size.
        job = await video_jobs.take_ready(db, body.video_job, sender.id, "dm", conv.id)
        return {"message_type": mtype, "media_url": job.url, "public_id": job.prefix,
                "width": job.width, "height": job.height, "poster_url": job.poster_url}
    if mtype == MessageType.AUDIO:
        if not body.media_token:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "A voice message needs a media_token.")
        if not body.duration_ms or body.duration_ms > settings.VOICE_MESSAGE_MAX_SECONDS * 1000 + 5000:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"Voice messages can be up to {settings.VOICE_MESSAGE_MAX_SECONDS // 60} minutes.")
        prefix = s3_media.dm_prefix(conv.id, body.media_token)
        url = await media_uploads.confirm_audio(prefix=prefix, user_id=sender.id, token=body.media_token)
        return {"message_type": mtype, "media_url": url, "public_id": prefix,
                "duration_ms": body.duration_ms}
    # IMAGE / VIDEO: read the upload back for the real url + dimensions, never trusting the client
    if not body.media_token:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Media messages need a media_token.")

    if mtype == MessageType.VIDEO:
        # Queued, not awaited: the clip lands when MediaConvert finishes. DM video is not
        # NSFW-scanned either, so no frame moderation here - only reportable.
        prefix = s3_media.dm_prefix(conv.id, body.media_token)
        url = await media_uploads.start_video(
            prefix=prefix, user_id=sender.id, token=body.media_token,
        )
        return {"message_type": mtype, "media_url": url, "public_id": prefix,
                "width": 0, "height": 0}

    # Content-addressed when the client told us the hash, so the same file sent to another
    # chat reuses the object instead of storing it twice.
    prefix = (s3_media.dm_content_prefix(sender.id, body.sha256) if body.sha256
              else s3_media.dm_prefix(conv.id, body.media_token))
    confirmed = await media_uploads.confirm(
        role="dm", prefix=prefix, user_id=sender.id, token=body.media_token,
        current_url=None, moderate=False,  # DMs are private: reportable, not scanned
    )
    return {"message_type": mtype, "media_url": confirmed.url, "public_id": prefix,
            "width": confirmed.width, "height": confirmed.height}


async def dispatch_message(db: AsyncSession, conv: Conversation, sender: User, message: Message,
                           *, push: bool = True) -> dict:
    """Serialize a freshly-committed message and fan it out (WS + push). Returns the dict."""
    msg_dict = await ser.serialize_message(db, message)
    event = {"type": realtime.EV_MESSAGE, "conversation_id": conv.id, "message": msg_dict}
    await svc.deliver(db, conv, event, sender, push_preview=svc.message_preview(message) if push else None)
    return msg_dict


async def _post_system(db: AsyncSession, conv: Conversation, actor: User, action: str,
                       target_ids=(), name: str | None = None, any_chat: bool = False) -> None:
    """Put a group event line in the chat and send it to the members live (never pushed).
    [any_chat] also posts it in a DM (theme changes, which both people see)."""
    if not conv.is_group and not any_chat:
        return
    try:
        message = await svc.add_system_message(db, conv, actor, action, list(target_ids), name)
        await db.commit()
        await db.refresh(message)
        await dispatch_message(db, conv, actor, message, push=False)
    except Exception:
        # The change itself is already committed; a missing event line mustn't undo it.
        logger.warning("group event line %s failed for conversation %s", action, conv.id, exc_info=True)
        await db.rollback()


async def process_send(db: AsyncSession, conv: Conversation, sender: User, body: SendMessageRequest) -> dict:
    if body.replying_to_id is not None:
        parent = await db.get(Message, body.replying_to_id)
        if parent is None or parent.conversation_id != conv.id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Replied-to message not in this conversation.")
    if body.view_limit is not None and body.type not in ("IMAGE", "VIDEO"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only photos and videos can be view-once.")
    if body.client_msg_id and body.video_job is not None:
        # A retry of a send that already went through: its job is consumed now, so answer
        # with the message rather than refusing the job a second time.
        dup = await db.scalar(select(Message).where(
            Message.sender_id == sender.id, Message.client_msg_id == body.client_msg_id))
        if dup is not None:
            return await ser.serialize_message(db, dup)
    fields = await _resolve_media(db, conv, sender, body)
    poster_url = fields.pop("poster_url", None)
    message, created = await svc.send_message(
        db, conv, sender, replying_to_id=body.replying_to_id,
        client_msg_id=body.client_msg_id, **fields,
    )
    if created and poster_url:
        message.poster_url = poster_url
    if created and body.view_limit is not None:
        message.view_limit = body.view_limit
    await db.commit()
    if not created:
        return await ser.serialize_message(db, message)
    await db.refresh(message)
    return await dispatch_message(db, conv, sender, message)


# Inbox / requests

async def _list_conversations(db, user_id, *, requests: bool, cursor, limit):
    # Blocking is mutually severing, so a DM with a blocked user is hidden from the list
    # entirely (inbox + the share-target picker the client builds from it). Groups stay.
    other = aliased(ConversationParticipant)
    blocked_dm = (
        select(other.user_id)
        .join(UserBlock, or_(
            and_(UserBlock.blocker_id == user_id, UserBlock.blocked_id == other.user_id),
            and_(UserBlock.blocker_id == other.user_id, UserBlock.blocked_id == user_id),
        ))
        .where(other.conversation_id == Conversation.id, other.user_id != user_id)
        .exists()
    )
    member = and_(ConversationParticipant.left_at.is_(None),
                  ConversationParticipant.accepted.is_(not requests))
    removed = ConversationParticipant.removed_up_to_message_id.is_not(None)
    # A group you were removed from stays where it was when that happened.
    activity = case((removed, ConversationParticipant.left_at), else_=Conversation.last_activity_at)
    where = [
        ConversationParticipant.user_id == user_id,
        member if requests else or_(member, removed),
        or_(Conversation.is_group.is_(True), ~blocked_dm),
        # deleted-for-you chats stay hidden until something new arrives
        or_(
            ConversationParticipant.cleared_up_to_message_id.is_(None),
            case((removed, ConversationParticipant.removed_up_to_message_id),
                 else_=Conversation.latest_message_id) > ConversationParticipant.cleared_up_to_message_id,
        ),
    ]
    stmt = (
        select(ConversationParticipant, Conversation)
        .join(Conversation, Conversation.id == ConversationParticipant.conversation_id)
        .where(*where)
        .order_by(activity.desc().nullslast(), Conversation.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        try:
            before = datetime.fromisoformat(cursor)
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Bad cursor.")
        stmt = stmt.where(activity < before)
    rows = (await db.execute(stmt)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = await ser.serialize_conversations(db, [(p, c) for p, c in rows], user_id)
    last = items[-1]["last_activity_at"] if items and has_more else None
    return items, (last.isoformat() if last else None)


@router.get("/conversations", response_model=ConversationsResponse)
async def list_conversations(
    cursor: str | None = Query(None),
    limit: int = Query(settings.CONVERSATIONS_PAGE_SIZE, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    items, next_cursor = await _list_conversations(db, current_user.id, requests=False, cursor=cursor, limit=limit)
    return ConversationsResponse(items=items, next_cursor=next_cursor)


@router.get("/conversations/requests", response_model=ConversationsResponse)
async def list_requests(
    cursor: str | None = Query(None),
    limit: int = Query(settings.CONVERSATIONS_PAGE_SIZE, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    items, next_cursor = await _list_conversations(db, current_user.id, requests=True, cursor=cursor, limit=limit)
    return ConversationsResponse(items=items, next_cursor=next_cursor)


# Create

# Opening chats and inviting people reaches strangers (a request row, and a push for an
# invite), so each is capped per user.
@router.post("/conversations/dm", response_model=ConversationDetail, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit(60, 3600, "startdm"))])
async def start_dm(
    body: StartDMRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv, _created = await svc.find_or_create_dm(db, current_user, body.user_id)
    await db.commit()
    return await _conversation_detail(db, conv, current_user.id)


@router.post("/conversations/group", response_model=ConversationDetail, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit(20, 3600, "creategroup"))])
async def create_group(
    body: CreateGroupRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv, added, invited = await svc.create_group(db, current_user, body.name, body.member_ids)
    await db.commit()
    await _post_system(db, conv, current_user, "created", name=conv.name)
    if added:
        await _post_system(db, conv, current_user, "added", added)
    if invited:
        await _post_system(db, conv, current_user, "invited", invited)
    await _announce_membership(db, conv, current_user, invited)
    return await _conversation_detail(db, conv, current_user.id)


async def _announce_membership(db: AsyncSession, conv: Conversation, actor: User, invited: list[int]) -> None:
    """Tell every member the group changed, and tell invitees (who get none of the group's
    traffic until they accept) that they've been asked in."""
    event = {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id}
    await svc.deliver(db, conv, event, actor)
    actor_name = actor.display_name or actor.username
    for uid in invited:
        try:
            await realtime.publish(uid, event)
            enqueue_push(uid, conv.name or "Group invite", f"{actor_name} invited you to a group",
                         {"type": "message", "conversation_id": str(conv.id)})
        except Exception:
            logger.warning("group invite notify failed for user %s", uid, exc_info=True)


# Detail

async def _conversation_detail(db: AsyncSession, conv: Conversation, viewer_id: int) -> ConversationDetail:
    mine = await svc.require_reader(db, conv.id, viewer_id)
    cutoff = mine.removed_up_to_message_id
    # Someone who was removed sees the members as they were then, not who came or went since.
    present = ConversationParticipant.left_at.is_(None) if cutoff is None else and_(
        ConversationParticipant.joined_at <= mine.left_at,
        or_(ConversationParticipant.left_at.is_(None), ConversationParticipant.left_at >= mine.left_at),
    )

    def mark(up_to: int | None) -> int | None:
        return up_to if cutoff is None or up_to is None else min(up_to, cutoff)

    summary = (await ser.serialize_conversations(db, [(mine, conv)], viewer_id))[0]
    rows = (await db.execute(
        select(ConversationParticipant, User)
        .join(User, User.id == ConversationParticipant.user_id)
        .where(ConversationParticipant.conversation_id == conv.id, present)
    )).all()
    participants = [
        ParticipantOut(
            user=UserMini(id=u.id, username=u.username, display_name=u.display_name,
                          profile_picture=u.profile_picture, subscription_tier=u.subscription_tier),
            role=p.role.value, accepted=p.accepted,
            last_read_message_id=mark(p.last_read_message_id),
            last_delivered_message_id=mark(p.last_delivered_message_id),
        )
        for p, u in rows
    ]
    return ConversationDetail(**summary, participants=participants,
                              theme_background=conv.theme_background, theme_colors=conv.theme_colors)


@router.get("/conversations/{conv_id}", response_model=ConversationDetail)
async def get_conversation(
    conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return await _conversation_detail(db, conv, current_user.id)


@router.post("/conversations/{conv_id}/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_request(conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await svc.accept_request(db, conv_id, current_user)
    await db.commit()
    conv = await db.get(Conversation, conv_id)
    if conv is not None and conv.is_group:
        await _post_system(db, conv, current_user, "joined")


@router.post("/conversations/{conv_id}/decline", status_code=status.HTTP_204_NO_CONTENT)
async def decline_request(conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await svc.decline_request(db, conv_id, current_user)
    await db.commit()


# Delete for you

@router.delete("/conversations/{conv_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Delete for you: your copy of the history goes, everyone else's stays. A group is also left."""
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    p = await svc.require_reader(db, conv_id, current_user.id)
    if p.removed_up_to_message_id is not None:  # already out: just drop the kept history
        p.removed_up_to_message_id = None
        await db.commit()
        return
    svc.clear_for(p, conv)
    await db.commit()
    if conv.is_group:
        await remove_member(conv_id, current_user.id, current_user=current_user, db=db)


# Mute

@router.put("/conversations/{conv_id}/mute", status_code=status.HTTP_204_NO_CONTENT)
async def mute_conversation(
    conv_id: int, body: MuteRequest | None = None,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """No body (old builds) or minutes=null mutes until unmuted."""
    p = await svc.require_member(db, conv_id, current_user.id)
    p.muted = True
    minutes = body.minutes if body else None
    p.muted_until = datetime.now(timezone.utc) + timedelta(minutes=minutes) if minutes else None
    await db.commit()


@router.delete("/conversations/{conv_id}/mute", status_code=status.HTTP_204_NO_CONTENT)
async def unmute_conversation(conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    p = await svc.require_member(db, conv_id, current_user.id)
    p.muted = False
    p.muted_until = None
    await db.commit()


# Messages: history + send + media

@router.get("/conversations/{conv_id}/messages", response_model=MessageHistoryResponse)
async def message_history(
    conv_id: int,
    cursor: int | None = Query(None, ge=1, description="oldest id from the previous page; omit to start"),
    limit: int = Query(settings.MESSAGES_PAGE_SIZE, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Most-recent-first page of messages; pass the last item's id as cursor to load older."""
    p = await svc.require_reader(db, conv_id, current_user.id)
    stmt = (
        select(Message).where(Message.conversation_id == conv_id, svc.visible_to(p))
        .order_by(Message.id.desc()).limit(limit + 1)
    )
    if cursor is not None:
        stmt = stmt.where(Message.id < cursor)
    rows = (await db.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = await ser.serialize_messages(db, rows)
    return MessageHistoryResponse(
        items=[MessageResponse(**m) for m in items],
        next_cursor=rows[-1].id if has_more and rows else None,
    )


@router.get("/conversations/{conv_id}/media", response_model=MessageHistoryResponse)
async def conversation_media(
    conv_id: int,
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(settings.MESSAGES_PAGE_SIZE, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Every photo, video and GIF in the conversation, newest first.

    Same shape and cursor as the message history, so the client reuses its paging. A deleted
    message keeps its row but loses its media, so those are filtered out rather than shown as
    gaps in the grid.
    """
    p = await svc.require_reader(db, conv_id, current_user.id)
    stmt = (
        select(Message).where(
            Message.conversation_id == conv_id,
            svc.visible_to(p),
            Message.message_type.in_([MessageType.IMAGE, MessageType.VIDEO, MessageType.GIF]),
            Message.is_deleted.is_(False),
            Message.media_url.is_not(None),
            Message.view_limit.is_(None),  # view-once media never lands in the gallery
        ).order_by(Message.id.desc()).limit(limit + 1)
    )
    if cursor is not None:
        stmt = stmt.where(Message.id < cursor)
    rows = (await db.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = await ser.serialize_messages(db, rows)
    return MessageHistoryResponse(
        items=[MessageResponse(**m) for m in items],
        next_cursor=rows[-1].id if has_more and rows else None,
    )


@router.post("/messages/{message_id}/view", response_model=ViewMediaResponse)
async def view_limited_media(
    message_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Open a view-once/twice photo or video: counts the view and hands out the URL, until the
    recipient's views are used up. The sender can't reopen what they sent (like Instagram)."""
    message = await db.get(Message, message_id)
    if message is None or message.is_deleted or message.view_limit is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    await svc.require_reader(db, message.conversation_id, current_user.id, message.id)
    if message.sender_id == current_user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't reopen media you sent to be viewed once.")
    views_left = await svc.use_view(db, message, current_user.id)
    await db.commit()
    # Everyone's copy of the message updates (the sender's shows "Opened").
    conv = await db.get(Conversation, message.conversation_id)
    if conv is not None:
        await db.refresh(message)
        msg_dict = await ser.serialize_message(db, message)
        await svc.deliver(db, conv, {"type": realtime.EV_MESSAGE_EDITED, "conversation_id": conv.id,
                                     "message": msg_dict}, current_user)
    return ViewMediaResponse(
        media_url=message.media_url, poster_url=message.poster_url, type=message.message_type.value,
        width=message.width, height=message.height, views_left=views_left,
    )


@router.get("/conversations/{conv_id}/links", response_model=LinksResponse)
async def conversation_links(
    conv_id: int,
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(settings.MESSAGES_PAGE_SIZE, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Links shared in the conversation, newest first.

    Matching is done in SQL so paging stays honest: filtering after the fetch would return
    short pages whenever a batch happened to contain no links.
    """
    p = await svc.require_reader(db, conv_id, current_user.id)
    stmt = (
        select(Message).where(
            Message.conversation_id == conv_id,
            svc.visible_to(p),
            Message.is_deleted.is_(False),
            Message.text.is_not(None),
            Message.text.op("~*")(r"https?://"),
        ).order_by(Message.id.desc()).limit(limit + 1)
    )
    if cursor is not None:
        stmt = stmt.where(Message.id < cursor)
    rows = (await db.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return LinksResponse(
        items=[
            SharedLink(message_id=m.id, sender_id=m.sender_id, url=url, time=m.time)
            for m in rows for url in extract_urls(m.text or "")
        ],
        next_cursor=rows[-1].id if has_more and rows else None,
    )


@router.post("/conversations/{conv_id}/messages", response_model=MessageResponse,
             dependencies=[Depends(rate_limit(120, 60, "sendmsg"))])
async def send_message(
    conv_id: int, body: SendMessageRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await svc.require_member(db, conv_id, current_user.id)
    msg_dict = await process_send(db, conv, current_user, body)
    return MessageResponse(**msg_dict)


@router.get("/messaging/media-access", response_model=MediaAccessResponse,
            dependencies=[Depends(rate_limit(30, 60, "mediaaccess"))])
async def media_access(_user: User = Depends(get_current_user)):
    """Cookies that let this client read DM media off the CDN.

    Scoped to every DM asset rather than one conversation: forwarding reuses the same object
    across conversations, so a per-conversation policy could not describe the grant. The
    client re-mints on launch and whenever a media request comes back 403.
    """
    if not cf_signing.configured():
        return MediaAccessResponse(cookies={}, expires_in=0, domain=settings.MEDIA_CDN_DOMAIN)
    return MediaAccessResponse(
        cookies=cf_signing.signed_cookies(),
        expires_in=settings.MEDIA_SIGNING_TTL_SEC,
        domain=settings.MEDIA_CDN_DOMAIN,
    )


@router.post("/conversations/{conv_id}/messages/upload-url",
             dependencies=[Depends(rate_limit(60, 300, "msgupload"))])
async def message_upload_url(
    conv_id: int, body: MediaUploadRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Upload target for a DM photo/video. DMs are private, so no NSFW moderation."""
    await svc.require_member(db, conv_id, current_user.id)
    ticket = await media_uploads.presign(
        current_user.id, body.content_type, body.size,
        video=body.kind == "video", audio=body.kind == "audio",
        # voice messages are recorded fresh each time: nothing to dedupe
        digest=None if body.kind == "audio" else body.sha256,
    )
    return {"media_token": ticket.media_token, "upload_url": ticket.upload_url,
            "headers": ticket.headers, "expires_in": ticket.expires_in,
            "deduped": ticket.deduped}


# Edit / delete

@router.patch("/messages/{message_id}", response_model=MessageResponse)
async def edit_message(
    message_id: int, body: EditMessageRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    message = await db.get(Message, message_id)
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    conv = await db.get(Conversation, message.conversation_id)
    await svc.require_member(db, message.conversation_id, current_user.id)  # not after leaving
    await svc.edit_message(db, message, current_user, body.text)
    await db.commit()
    await db.refresh(message)
    msg_dict = await ser.serialize_message(db, message)
    await svc.deliver(db, conv, {"type": realtime.EV_MESSAGE_EDITED, "conversation_id": conv.id,
                                 "message": msg_dict}, current_user)
    return MessageResponse(**msg_dict)


@router.delete("/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_message(
    message_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    message = await db.get(Message, message_id)
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    if message.sender_id != current_user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only delete your own messages.")
    conv = await db.get(Conversation, message.conversation_id)
    to_destroy = await svc.delete_message(db, message)
    await db.commit()
    if to_destroy is not None:
        await s3_media.delete_media(to_destroy[0])
    await svc.deliver(db, conv, {"type": realtime.EV_MESSAGE_DELETED, "conversation_id": conv.id,
                                 "message_id": message.id}, current_user)


# Reactions

@router.put("/messages/{message_id}/reaction", status_code=status.HTTP_204_NO_CONTENT,
            dependencies=[Depends(rate_limit(120, 60, "react"))])
async def react(
    message_id: int, body: ReactionRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    message = await db.get(Message, message_id)
    if message is None or message.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    conv = await db.get(Conversation, message.conversation_id)
    await svc.require_member(db, conv.id, current_user.id)
    await svc.set_reaction(db, message, current_user, body.emoji)
    await db.commit()
    await svc.deliver(db, conv, {"type": realtime.EV_REACTION, "conversation_id": conv.id,
                                 "message_id": message.id, "user_id": current_user.id,
                                 "emoji": body.emoji}, current_user,
                      push_preview=None)


@router.delete("/messages/{message_id}/reaction", status_code=status.HTTP_204_NO_CONTENT)
async def unreact(
    message_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    message = await db.get(Message, message_id)
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    conv = await db.get(Conversation, message.conversation_id)
    await svc.remove_reaction(db, message, current_user)
    await db.commit()
    await svc.deliver(db, conv, {"type": realtime.EV_REACTION, "conversation_id": conv.id,
                                 "message_id": message.id, "user_id": current_user.id,
                                 "emoji": None}, current_user)


# Receipts

@router.post("/conversations/{conv_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(
    conv_id: int, body: MarkReadRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await svc.require_member(db, conv_id, current_user.id)
    await svc.mark_read(db, conv_id, current_user, body.up_to_message_id)
    await db.commit()
    conv = await db.get(Conversation, conv_id)
    await svc.deliver(db, conv, {"type": realtime.EV_READ, "conversation_id": conv_id,
                                 "user_id": current_user.id, "last_read_message_id": body.up_to_message_id},
                      current_user)


# Group management (admin)

async def _require_admin(db: AsyncSession, conv: Conversation, user_id: int) -> None:
    if not conv.is_group:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Not a group conversation.")
    p = await svc.require_member(db, conv.id, user_id)
    if p.role != ParticipantRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only.")


@router.post("/conversations/{conv_id}/members", response_model=ConversationDetail,
             dependencies=[Depends(rate_limit(60, 3600, "addmembers"))])
async def add_members(
    conv_id: int, body: AddMembersRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await _require_admin(db, conv, current_user.id)
    added, invited = await svc.add_members(db, conv, current_user, body.user_ids)
    await db.commit()
    if added:
        await _post_system(db, conv, current_user, "added", added)
    if invited:
        await _post_system(db, conv, current_user, "invited", invited)
    await _announce_membership(db, conv, current_user, invited)
    return await _conversation_detail(db, conv, current_user.id)


@router.delete("/conversations/{conv_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    conv_id: int, user_id: int,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    if user_id != current_user.id:  # removing someone else requires admin; leaving doesn't
        await _require_admin(db, conv, current_user.id)
    target = await svc.require_member(db, conv_id, user_id)
    heir = await svc.remove_member(db, conv_id, user_id)
    if user_id != current_user.id and target.accepted:
        # They keep the group, read-only, up to and including this line; so it is saved with
        # the removal rather than after it.
        line = await svc.add_system_message(db, conv, current_user, "removed", [user_id])
        target.removed_up_to_message_id = line.id
        target.unread_count = 0
        await db.commit()
        await db.refresh(line)
        await dispatch_message(db, conv, current_user, line, push=False)
        try:  # deliver only reaches members, and their open chat has to change too
            await realtime.publish(user_id, {"type": realtime.EV_CONVERSATION_UPDATE,
                                             "conversation_id": conv.id})
        except Exception:
            logger.warning("removal notify failed for user %s", user_id, exc_info=True)
    else:
        await db.commit()
        # A cancelled invite: they never joined, so there is no history to keep.
        await _post_system(db, conv, current_user, *(
            ("left",) if user_id == current_user.id else ("removed", [user_id])))
    if heir is not None:
        heir_user = await db.get(User, heir)
        if heir_user is not None:
            await _post_system(db, conv, heir_user, "became_admin")
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)


@router.post("/conversations/{conv_id}/members/{user_id}/admin", status_code=status.HTTP_204_NO_CONTENT)
async def promote_admin(
    conv_id: int, user_id: int,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await _require_admin(db, conv, current_user.id)
    await svc.promote_admin(db, conv_id, user_id)
    await db.commit()
    await _post_system(db, conv, current_user, "promoted", [user_id])
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)


@router.delete("/conversations/{conv_id}/members/{user_id}/admin", status_code=status.HTTP_204_NO_CONTENT)
async def demote_admin(
    conv_id: int, user_id: int,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Back to member (any admin may, including stepping down themselves), never the last one."""
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await _require_admin(db, conv, current_user.id)
    await svc.demote_admin(db, conv_id, user_id)
    await db.commit()
    await _post_system(db, conv, current_user, "demoted", [user_id])
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)


@router.patch("/conversations/{conv_id}", response_model=ConversationDetail)
async def update_group(
    conv_id: int, body: UpdateGroupRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await _require_admin(db, conv, current_user.id)
    renamed = body.name is not None and (body.name.strip() or None) != conv.name
    if body.name is not None:
        conv.name = body.name.strip() or None
    await db.commit()
    if renamed:
        await _post_system(db, conv, current_user, "renamed", name=conv.name)
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)
    return await _conversation_detail(db, conv, current_user.id)


# Group picture (admin; signed Cloudinary upload + 12 adaptive colors, like event images)

async def _admin_group(conv_id: int, user_id: int, db: AsyncSession) -> Conversation:
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    await _require_admin(db, conv, user_id)
    return conv


@router.post("/conversations/{conv_id}/picture/upload-url", response_model=ImageUploadTicket,
             dependencies=[Depends(rate_limit(20, 300, "convpic"))])
async def conversation_picture_upload_url(
    conv_id: int, body: ImageUploadRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await _admin_group(conv_id, current_user.id, db)
    ticket = await media_uploads.presign(current_user.id, body.content_type, body.size)
    return ImageUploadTicket(**asdict(ticket))


@router.put("/conversations/{conv_id}/picture", response_model=ConversationDetail)
async def set_conversation_picture(
    conv_id: int, body: ConfirmImageRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    from app.utils.colors import COLOR_FIELDS

    conv = await _admin_group(conv_id, current_user.id, db)
    confirmed = await media_uploads.confirm(
        role="avatar",
        prefix=s3_media.conversation_prefix(conv_id),
        user_id=current_user.id,
        token=body.media_token,
        current_url=conv.picture,
    )
    conv.picture = confirmed.url
    for field in COLOR_FIELDS:
        setattr(conv, field, confirmed.colors[field])
    await db.commit()
    await _post_system(db, conv, current_user, "photo_changed")
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)
    return await _conversation_detail(db, conv, current_user.id)


@router.delete("/conversations/{conv_id}/picture", response_model=ConversationDetail)
async def delete_conversation_picture(
    conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    from app.utils.colors import COLOR_FIELDS

    conv = await _admin_group(conv_id, current_user.id, db)
    await s3_media.delete_media(s3_media.conversation_prefix(conv_id))
    conv.picture = None
    for field in COLOR_FIELDS:
        setattr(conv, field, "")
    await db.commit()
    await _post_system(db, conv, current_user, "photo_removed")
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id},
                      current_user)
    return await _conversation_detail(db, conv, current_user.id)


# Chat theme (any member, DM or group; everyone sees it)

async def _theme_conversation(conv_id: int, user_id: int, db: AsyncSession) -> Conversation:
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    me = await svc.require_member(db, conv.id, user_id)
    if me.left_at is not None or not me.accepted:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Join the conversation to change its theme.")
    if not conv.is_group:
        other = await db.scalar(
            select(ConversationParticipant.user_id).where(
                ConversationParticipant.conversation_id == conv.id,
                ConversationParticipant.user_id != user_id,
            )
        )
        if other is not None and await is_blocked_either(db, user_id, other):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't change this conversation.")
    return conv


async def _theme_changed(db: AsyncSession, conv: Conversation, actor: User, action: str) -> ConversationDetail:
    await db.commit()
    await _post_system(db, conv, actor, action, any_chat=True)
    await svc.deliver(db, conv, {"type": realtime.EV_CONVERSATION_UPDATE, "conversation_id": conv.id}, actor)
    return await _conversation_detail(db, conv, actor.id)


@router.post("/conversations/{conv_id}/theme/background/upload-url", response_model=ImageUploadTicket,
             dependencies=[Depends(rate_limit(20, 300, "convtheme"))])
async def theme_background_upload_url(
    conv_id: int, body: ImageUploadRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await _theme_conversation(conv_id, current_user.id, db)
    ticket = await media_uploads.presign(current_user.id, body.content_type, body.size)
    return ImageUploadTicket(**asdict(ticket))


@router.put("/conversations/{conv_id}/theme/background", response_model=ConversationDetail)
async def set_theme_background(
    conv_id: int, body: ConfirmImageRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Set the background (already cropped to a phone screen by the app). Its colors become
    the chat's, replacing any picked by hand. Not moderated, like the media sent in a chat:
    it's private to the conversation and reportable there."""
    conv = await _theme_conversation(conv_id, current_user.id, db)
    confirmed = await media_uploads.confirm(
        role="banner",
        prefix=s3_media.conversation_theme_prefix(conv_id),
        user_id=current_user.id,
        token=body.media_token,
        current_url=conv.theme_background,
        moderate=False,
    )
    conv.theme_background = confirmed.url
    conv.theme_colors = dict(confirmed.colors)
    return await _theme_changed(db, conv, current_user, "theme_changed")


@router.put("/conversations/{conv_id}/theme/colors", response_model=ConversationDetail)
async def set_theme_colors(
    conv_id: int, body: ThemeColorsRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Use hand-picked colors instead of the background's (or with no background at all)."""
    from app.utils.colors import palette_from_picks

    conv = await _theme_conversation(conv_id, current_user.id, db)
    conv.theme_colors = palette_from_picks(body.primary, body.secondary)
    return await _theme_changed(db, conv, current_user, "theme_changed")


@router.delete("/conversations/{conv_id}/theme", response_model=ConversationDetail)
async def clear_theme(
    conv_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    conv = await _theme_conversation(conv_id, current_user.id, db)
    if conv.theme_background is None and conv.theme_colors is None:
        return await _conversation_detail(db, conv, current_user.id)
    if conv.theme_background:
        await s3_media.delete_media(s3_media.conversation_theme_prefix(conv_id))
    conv.theme_background = None
    conv.theme_colors = None
    return await _theme_changed(db, conv, current_user, "theme_removed")


# Sharing (post/review, profile, or catalog object into one or more conversations)

FORWARDABLE_TYPES = (MessageType.TEXT, MessageType.IMAGE, MessageType.VIDEO, MessageType.GIF,
                     MessageType.SHARE, MessageType.AUDIO)


async def _forward_one(db: AsyncSession, conv: Conversation, user: User, source: Message) -> Message:
    """A copy of [source] in [conv], sent by [user].

    Media points at the same stored object rather than a copy: the sender already had access,
    the renditions already exist, and DM media is read through a cookie scoped to every DM asset
    rather than one conversation, so a reference from elsewhere still resolves. A share carries
    the entity on without the original sender's caption.
    """
    message, _ = await svc.send_message(
        db, conv, user,
        message_type=source.message_type,
        text=source.text if source.message_type == MessageType.TEXT else None,
        media_url=source.media_url,
        public_id=source.public_id,
        width=source.width, height=source.height,
        shared_content_type=source.shared_content_type,
        shared_object_id=source.shared_object_id,
        forwarded=True,
        duration_ms=source.duration_ms,
        gif_id=source.gif_id,
    )
    message.poster_url = source.poster_url
    await db.commit()
    await db.refresh(message)
    await dispatch_message(db, conv, user, message)
    return message


async def _forward(db: AsyncSession, user: User, message_ids: list[int], conversation_ids: list[int],
                   note: str | None) -> ShareResponse:
    sources = []
    for mid in dict.fromkeys(message_ids):
        source = await db.get(Message, mid)
        if source is None or source.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
        # You may only forward what you can read.
        await svc.require_reader(db, source.conversation_id, user.id, source.id)
        if source.message_type not in FORWARDABLE_TYPES or source.view_limit is not None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That message can't be forwarded.")
        sources.append(source)
    sources.sort(key=lambda m: m.id)  # keep the order they were originally sent in

    convs = await _forward_targets(db, conversation_ids, user)
    results = []
    for conv in convs:
        for source in sources:
            message = await _forward_one(db, conv, user, source)
            results.append(ShareResult(conversation_id=conv.id, message_id=message.id))
        if note and note.strip():
            message, _ = await svc.send_message(db, conv, user, message_type=MessageType.TEXT, text=note.strip())
            await db.commit()
            await db.refresh(message)
            await dispatch_message(db, conv, user, message)
    return ShareResponse(results=results)


@router.post("/messages/forward", response_model=ShareResponse,
             dependencies=[Depends(rate_limit(30, 300, "forward"))])
async def forward_messages(
    body: ForwardManyRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Forward one or more messages (any kind) to one or more conversations, in their original
    order, each target getting its own copies; an optional note follows them as a text."""
    return await _forward(db, current_user, body.message_ids, body.conversation_ids, body.text)


@router.post("/messages/{message_id}/forward", response_model=ShareResponse,
             dependencies=[Depends(rate_limit(30, 300, "forward"))])
async def forward_message(
    message_id: int, body: ForwardRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Single-message form of POST /messages/forward (kept for older app builds)."""
    return await _forward(db, current_user, [message_id], body.conversation_ids, body.text)


async def _forward_targets(db: AsyncSession, conversation_ids: list[int], user: User) -> list:
    """Validate every target before sending to any, so a bad one cannot leave a partial
    fan-out behind."""
    convs = []
    for cid in list(dict.fromkeys(conversation_ids)):
        conv = await db.get(Conversation, cid)
        if conv is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Conversation {cid} not found.")
        await svc.require_member(db, conv.id, user.id)
        if not conv.is_group:
            other = await db.scalar(
                select(ConversationParticipant.user_id).where(
                    ConversationParticipant.conversation_id == conv.id,
                    ConversationParticipant.user_id != user.id,
                )
            )
            if other is not None and await is_blocked_either(db, user.id, other):
                raise HTTPException(status.HTTP_403_FORBIDDEN,
                                    f"You can't message in conversation {cid}.")
        convs.append(conv)
    return convs


@router.post("/share", response_model=ShareResponse,
             dependencies=[Depends(rate_limit(30, 300, "share"))])
async def share_to_conversations(
    body: ShareRequest, current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if body.content_type not in share_svc.SHAREABLE_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"content_type must be one of {sorted(share_svc.SHAREABLE_TYPES)}")
    if not await share_svc.entity_exists(db, body.content_type, body.object_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That item can't be shared (not found).")

    conv_ids = list(dict.fromkeys(body.conversation_ids))  # dedup, preserve order
    convs = []
    # Validate membership AND DM blocks up front so a bad target doesn't leave a partial
    # fan-out (some conversations already sent to, then a later one 403s).
    for cid in conv_ids:
        conv = await db.get(Conversation, cid)
        if conv is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Conversation {cid} not found.")
        await svc.require_member(db, conv.id, current_user.id)
        if not conv.is_group:
            other = await db.scalar(
                select(ConversationParticipant.user_id).where(
                    ConversationParticipant.conversation_id == conv.id,
                    ConversationParticipant.user_id != current_user.id,
                )
            )
            if other is not None and await is_blocked_either(db, current_user.id, other):
                raise HTTPException(status.HTTP_403_FORBIDDEN,
                                    f"You can't message in conversation {cid}.")
        convs.append(conv)

    results = []
    for conv in convs:
        message, _ = await svc.send_message(
            db, conv, current_user, message_type=MessageType.SHARE, text=body.text,
            shared_content_type=body.content_type, shared_object_id=body.object_id,
        )
        await db.commit()
        await db.refresh(message)
        await dispatch_message(db, conv, current_user, message)
        results.append(ShareResult(conversation_id=conv.id, message_id=message.id))
    return ShareResponse(results=results)
