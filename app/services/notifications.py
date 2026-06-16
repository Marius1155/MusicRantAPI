"""In-app notification coalescing (Option B: one open unread row per target, fresh row
after read) + the pure push-throttle decision. Redis state and FCM live in the worker."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.social import Notification, NotificationType
from app.models.user import UserSettings

# Push at these batch sizes regardless of cooldown (naturally rarer as a post grows).
MILESTONES = {10, 100, 1000, 10000}

# NotificationType -> the UserSettings toggle that gates it (in-app + push).
_TYPE_TOGGLE = {
    NotificationType.LIKE: "notif_likes",
    NotificationType.REPLY: "notif_replies",
    NotificationType.REPOST: "notif_reposts",
    NotificationType.FOLLOW: "notif_follows",
    NotificationType.MENTION: "notif_mentions",
}


async def get_or_create_settings(db: AsyncSession, user_id: int) -> UserSettings:
    """The user's settings row, created with defaults on first access."""
    row = await db.get(UserSettings, user_id)
    if row is None:
        row = UserSettings(user_id=user_id)
        db.add(row)
        await db.flush()
    return row


def notif_type_enabled(prefs: UserSettings, ntype: NotificationType) -> bool:
    return bool(getattr(prefs, _TYPE_TOGGLE[ntype], True))


def should_push(last_ts: float | None, now: float, count: int, cooldown_sec: int,
                milestones: set[int] = MILESTONES) -> bool:
    """First activity -> push; then one push per cooldown window; plus milestone pushes."""
    if last_ts is None:
        return True
    if now - last_ts >= cooldown_sec:
        return True
    return count in milestones


async def record_notification(
    db: AsyncSession, recipient_id: int, ntype: NotificationType,
    target_review_id: int | None, actor_id: int
) -> Notification:
    """Bump the open unread row for (recipient, type, target), or start a fresh one.
    target_review_id is None for targetless types (FOLLOW)."""
    target_cond = (
        Notification.target_review_id.is_(None) if target_review_id is None
        else Notification.target_review_id == target_review_id
    )
    row = await db.scalar(
        select(Notification).where(
            Notification.recipient_id == recipient_id,
            Notification.type == ntype,
            target_cond,
            Notification.is_read.is_(False),
        ).order_by(Notification.created_at.desc()).limit(1)
    )
    if row is None:
        row = Notification(
            recipient_id=recipient_id, type=ntype, target_review_id=target_review_id,
            count=1, recent_actor_ids=[actor_id], is_read=False,
        )
        db.add(row)
        return row
    row.count += 1
    # most-recent-first, de-duped, capped (reassign so SQLAlchemy sees the ARRAY change)
    actors = [actor_id] + [a for a in row.recent_actor_ids if a != actor_id]
    row.recent_actor_ids = actors[: settings.NOTIF_RECENT_ACTORS]
    row.is_read = False
    return row
