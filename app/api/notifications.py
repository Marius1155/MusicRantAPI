"""In-app notification feed (coalesced rows) + unread badge + mark-read."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.database import get_db
from app.models.social import Notification
from app.models.user import User
from app.schemas.notification import (
    MarkReadRequest, NotificationActor, NotificationFeedResponse, NotificationResponse,
    UnreadCountResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationFeedResponse)
async def list_notifications(
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Newest first; coalesced (one row per target+type per unread batch)."""
    where = Notification.recipient_id == current_user.id
    total = await db.scalar(select(func.count()).select_from(Notification).where(where))
    rows = (await db.execute(
        select(Notification).where(where).order_by(Notification.updated_at.desc()).limit(limit).offset(offset)
    )).scalars().all()
    actor_ids = {aid for r in rows for aid in r.recent_actor_ids}
    actors: dict[int, NotificationActor] = {}
    if actor_ids:
        users = (await db.execute(select(User).where(User.id.in_(actor_ids)))).scalars().all()
        actors = {u.id: NotificationActor.model_validate(u) for u in users}
    items = []
    for r in rows:
        item = NotificationResponse.model_validate(r)
        item.actors = [actors[a] for a in r.recent_actor_ids if a in actors]
        items.append(item)
    return NotificationFeedResponse(items=items, total=total or 0, limit=limit, offset=offset)


@router.get("/unread-count", response_model=UnreadCountResponse)
async def unread_count(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    n = await db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.recipient_id == current_user.id, Notification.is_read.is_(False)
        )
    )
    return UnreadCountResponse(unread=n or 0)


@router.post("/read", status_code=204)
async def mark_read(
    body: MarkReadRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Mark specific notifications read, or all when ids is omitted.

    updated_at is when the latest actor arrived (what the app shows as "5h ago" and sorts by),
    so it's written back unchanged: the column's onupdate would otherwise stamp every row with
    the moment it was read. Only unread rows are touched."""
    stmt = update(Notification).where(
        Notification.recipient_id == current_user.id, Notification.is_read.is_(False),
    )
    if body.ids:
        stmt = stmt.where(Notification.id.in_(body.ids))
    await db.execute(stmt.values(is_read=True, updated_at=Notification.updated_at))
    await db.commit()
