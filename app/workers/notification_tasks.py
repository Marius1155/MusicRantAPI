"""Push-notification fan-out via FCM (high-priority queue).

Call enqueue_push(...) from anywhere; the worker looks up the user's device
tokens, sends one multicast, and prunes any dead tokens.
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.core import realtime
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.tasks import run_bg
from app.core.redis import last_push_ts, mark_pushed, push_cap_ok
from app.integrations.fcm import send_to_tokens
from app.models.social import NotificationType, Review
from app.models.user import User
from app.services.devices import clear_fcm_tokens, get_user_fcm_tokens
from app.services.notifications import (
    get_or_create_settings, notif_type_enabled, record_notification, should_push,
)
from app.services.relationships import follows, is_blocked_either, is_muting
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name="app.workers.notification_tasks.send_push", max_retries=3)
def send_push(self, user_id: int, title: str, body: str, data: dict | None = None) -> None:
    try:
        run_async(_send_push(user_id, title, body, data))
    except Exception as exc:  # transient FCM/DB error, retry a few times
        raise self.retry(countdown=10, exc=exc)


async def _send_push(user_id: int, title: str, body: str, data: dict | None) -> None:
    async with async_session_factory() as session:
        tokens = await get_user_fcm_tokens(session, user_id)
    if not tokens:
        return
    dead = send_to_tokens(tokens, title, body, data)
    if dead:
        async with async_session_factory() as session:
            await clear_fcm_tokens(session, dead)


def enqueue_push(
    user_id: int, title: str, body: str, data: dict | None = None
) -> None:
    """Fire-and-forget a push to all of a user's devices."""
    run_bg(send_push.apply_async, args=[user_id, title, body, data], queue="high_priority")


async def _push_from_worker(user_id: int, title: str, body: str, data: dict | None) -> None:
    """Queue a push from inside a task and wait for the enqueue to finish.

    enqueue_push is fire-and-forget on the running loop, which suits a request. A task's loop
    is closed the moment the task returns, cancelling whatever is still pending on it, and
    the throttle has already recorded the push as sent by then."""
    await asyncio.to_thread(
        send_push.apply_async, args=[user_id, title, body, data], queue="high_priority"
    )


# Like / reply notifications: coalesce in-app (always), throttle push (Redis).

def enqueue_like_notification(actor_id: int, review_id: int) -> None:
    run_bg(notify_like.apply_async, args=[actor_id, review_id], queue="high_priority")


def enqueue_reply_notification(reply_id: int) -> None:
    run_bg(notify_reply.apply_async, args=[reply_id], queue="high_priority")


def enqueue_repost_notification(actor_id: int, original_id: int) -> None:
    run_bg(notify_repost.apply_async, args=[actor_id, original_id], queue="high_priority")


def enqueue_follow_notification(actor_id: int, recipient_id: int) -> None:
    run_bg(notify_follow.apply_async, args=[actor_id, recipient_id], queue="high_priority")


def enqueue_mention_notification(actor_id: int, review_id: int, recipient_id: int) -> None:
    run_bg(notify_mention.apply_async, args=[actor_id, review_id, recipient_id], queue="high_priority")


async def _actor_name(session, actor_id: int) -> str:
    user = await session.get(User, actor_id)
    if user is None:
        return "Someone"
    return user.display_name or user.username


_VERBS = {NotificationType.LIKE: "liked", NotificationType.REPLY: "replied to",
          NotificationType.REPOST: "reposted", NotificationType.FOLLOW: "followed",
          NotificationType.MENTION: "mentioned"}
_TITLES = {NotificationType.LIKE: ("New like", "New likes"),
           NotificationType.REPLY: ("New reply", "New replies"),
           NotificationType.REPOST: ("New repost", "New reposts"),
           NotificationType.FOLLOW: ("New follower", "New followers"),
           NotificationType.MENTION: ("New mention", "New mentions")}


async def _maybe_push(recipient_id, ntype, target_id, count, actor_name, target_kind,
                      cooldown, bypass) -> None:
    """Decide (Redis) whether to actually buzz the device, honoring the global per-minute cap.
    target_id is None for targetless types (FOLLOW)."""
    key = f"notifpush:{recipient_id}:{ntype.value}:{target_id or 0}"
    if not bypass:
        if not should_push(await last_push_ts(key), time.time(), count, cooldown):
            return
    if not await push_cap_ok(recipient_id, settings.NOTIF_GLOBAL_PUSH_CAP, settings.NOTIF_GLOBAL_PUSH_WINDOW_SEC):
        return
    await mark_pushed(key, settings.NOTIF_PUSH_STATE_TTL_SEC)

    title = _TITLES[ntype][0 if count <= 1 else 1]
    await _push_from_worker(recipient_id, title, _body(ntype, count, actor_name, target_kind),
                            {"type": ntype.value.lower(), "target_review_id": target_id})


def _body(ntype, count, actor_name, target_kind) -> str:
    single = count <= 1
    if ntype == NotificationType.FOLLOW:
        return (f"{actor_name} followed you" if single
                else f"{actor_name} and {count - 1} others followed you")
    if ntype == NotificationType.MENTION:
        return (f"{actor_name} mentioned you in a {target_kind}" if single
                else f"{actor_name} and {count - 1} others mentioned you")
    verb = _VERBS[ntype]
    return (f"{actor_name} {verb} your {target_kind}" if single
            else f"{actor_name} and {count - 1} others {verb} your {target_kind}")


async def _notify_out(push_ok, actor_id, recipient_id, ntype, target_id, count, actor_name, target_kind,
                      cooldown, bypass) -> None:
    """Deliver a recorded notification: live to an open app (the in-app banner), otherwise as a
    push. Someone in the app gets the banner instead of a push, as with messages."""
    in_app = False
    try:
        in_app = await realtime.get_presence(recipient_id) is not None
        if in_app:
            async with async_session_factory() as session:
                actor = await session.get(User, actor_id)
            await realtime.publish(recipient_id, {
                "type": realtime.EV_NOTIFICATION,
                "kind": ntype.value.lower(),
                "target_review_id": target_id,
                # This one event, not the coalesced count: the banner is about what just happened.
                "text": _body(ntype, 1, actor_name, target_kind),
                "actor": None if actor is None else {
                    "id": actor.id, "username": actor.username,
                    "display_name": actor.display_name, "profile_picture": actor.profile_picture,
                    "subscription_tier": actor.subscription_tier.value,
                },
            })
    except Exception:
        logger.warning("live notification failed for user %s", recipient_id, exc_info=True)
    if push_ok and not in_app:
        await _maybe_push(recipient_id, ntype, target_id, count, actor_name, target_kind, cooldown, bypass)


@celery_app.task(name="app.workers.notification_tasks.notify_like")
def notify_like(actor_id: int, review_id: int) -> None:
    run_async(_notify_like(actor_id, review_id))


async def _notify_like(actor_id: int, review_id: int) -> None:
    async with async_session_factory() as session:
        target = await session.get(Review, review_id)
        if target is None or target.is_deleted:
            return
        recipient_id = target.user_id
        if recipient_id == actor_id:
            return
        if await is_blocked_either(session, actor_id, recipient_id):
            return
        if await is_muting(session, recipient_id, actor_id):
            return
        prefs = await get_or_create_settings(session, recipient_id)
        if not notif_type_enabled(prefs, NotificationType.LIKE):
            return
        row = await record_notification(session, recipient_id, NotificationType.LIKE, review_id, actor_id)
        count = row.count
        actor_name = await _actor_name(session, actor_id)
        target_kind = ("review" if target.content_type
                       else "repost" if target.repost_of_id else "post")
        push_ok = prefs.push_enabled
        await session.commit()
    await _notify_out(push_ok, actor_id, recipient_id, NotificationType.LIKE, review_id, count, actor_name,
                          target_kind, settings.NOTIF_PUSH_COOLDOWN_SEC, bypass=False)


@celery_app.task(name="app.workers.notification_tasks.notify_reply")
def notify_reply(reply_id: int) -> None:
    run_async(_notify_reply(reply_id))


async def _notify_reply(reply_id: int) -> None:
    async with async_session_factory() as session:
        reply = await session.get(Review, reply_id)
        if reply is None or reply.is_deleted or reply.parent_id is None:
            return
        parent = await session.get(Review, reply.parent_id)
        if parent is None or parent.is_deleted:
            return
        recipient_id, actor_id = parent.user_id, reply.user_id
        if recipient_id == actor_id:
            return
        if await is_blocked_either(session, actor_id, recipient_id):
            return
        if await is_muting(session, recipient_id, actor_id):
            return
        prefs = await get_or_create_settings(session, recipient_id)
        if not notif_type_enabled(prefs, NotificationType.REPLY):
            return
        row = await record_notification(session, recipient_id, NotificationType.REPLY, parent.id, actor_id)
        count = row.count
        actor_name = await _actor_name(session, actor_id)
        target_kind = "review" if parent.content_type else "post"
        # replies from someone the recipient follows skip the per-target throttle
        bypass = await follows(session, recipient_id, actor_id)
        push_ok = prefs.push_enabled
        await session.commit()
    await _notify_out(push_ok, actor_id, recipient_id, NotificationType.REPLY, parent.id, count, actor_name,
                          target_kind, settings.NOTIF_REPLY_PUSH_COOLDOWN_SEC, bypass=bypass)


@celery_app.task(name="app.workers.notification_tasks.notify_follow")
def notify_follow(actor_id: int, recipient_id: int) -> None:
    run_async(_notify_follow(actor_id, recipient_id))


async def _notify_follow(actor_id: int, recipient_id: int) -> None:
    if recipient_id == actor_id:
        return
    async with async_session_factory() as session:
        if await is_blocked_either(session, actor_id, recipient_id):
            return
        if await is_muting(session, recipient_id, actor_id):
            return
        prefs = await get_or_create_settings(session, recipient_id)
        if not notif_type_enabled(prefs, NotificationType.FOLLOW):
            return
        row = await record_notification(session, recipient_id, NotificationType.FOLLOW, None, actor_id)
        count = row.count
        actor_name = await _actor_name(session, actor_id)
        push_ok = prefs.push_enabled
        await session.commit()
    await _notify_out(push_ok, actor_id, recipient_id, NotificationType.FOLLOW, None, count, actor_name,
                          None, settings.NOTIF_PUSH_COOLDOWN_SEC, bypass=False)


@celery_app.task(name="app.workers.notification_tasks.notify_repost")
def notify_repost(actor_id: int, original_id: int) -> None:
    run_async(_notify_repost(actor_id, original_id))


async def _notify_repost(actor_id: int, original_id: int) -> None:
    async with async_session_factory() as session:
        original = await session.get(Review, original_id)
        if original is None or original.is_deleted:
            return
        recipient_id = original.user_id
        if recipient_id == actor_id:
            return
        if await is_blocked_either(session, actor_id, recipient_id):
            return
        if await is_muting(session, recipient_id, actor_id):
            return
        prefs = await get_or_create_settings(session, recipient_id)
        if not notif_type_enabled(prefs, NotificationType.REPOST):
            return
        row = await record_notification(session, recipient_id, NotificationType.REPOST, original_id, actor_id)
        count = row.count
        actor_name = await _actor_name(session, actor_id)
        target_kind = "review" if original.content_type else "post"
        push_ok = prefs.push_enabled
        await session.commit()
    await _notify_out(push_ok, actor_id, recipient_id, NotificationType.REPOST, original_id, count, actor_name,
                          target_kind, settings.NOTIF_PUSH_COOLDOWN_SEC, bypass=False)


@celery_app.task(name="app.workers.notification_tasks.notify_mention")
def notify_mention(actor_id: int, review_id: int, recipient_id: int) -> None:
    run_async(_notify_mention(actor_id, review_id, recipient_id))


async def _notify_mention(actor_id: int, review_id: int, recipient_id: int) -> None:
    if recipient_id == actor_id:
        return
    async with async_session_factory() as session:
        target = await session.get(Review, review_id)
        if target is None or target.is_deleted:
            return
        if await is_blocked_either(session, actor_id, recipient_id):
            return
        if await is_muting(session, recipient_id, actor_id):
            return
        prefs = await get_or_create_settings(session, recipient_id)
        if not notif_type_enabled(prefs, NotificationType.MENTION):
            return
        row = await record_notification(session, recipient_id, NotificationType.MENTION, review_id, actor_id)
        count = row.count
        actor_name = await _actor_name(session, actor_id)
        target_kind = "review" if target.content_type else "post"
        push_ok = prefs.push_enabled
        await session.commit()
    await _notify_out(push_ok, actor_id, recipient_id, NotificationType.MENTION, review_id, count, actor_name,
                          target_kind, settings.NOTIF_REPLY_PUSH_COOLDOWN_SEC, bypass=False)


# Post taken down by moderation: a system notice, not a social one, so it ignores the
# notification toggles and the push throttle - the author should always learn about it.

POST_REMOVED_TITLE = "Post removed"
POST_REMOVED_BODY = "Your post was removed because its video breaks our content rules."


def enqueue_post_removed_notification(review_id: int) -> None:
    run_bg(notify_post_removed.apply_async, args=[review_id], queue="high_priority")


@celery_app.task(name="app.workers.notification_tasks.notify_post_removed")
def notify_post_removed(review_id: int) -> None:
    run_async(_notify_post_removed(review_id))


async def _notify_post_removed(review_id: int) -> None:
    from app.models.social import Notification

    async with async_session_factory() as session:
        review = await session.get(Review, review_id)
        if review is None:
            return
        recipient_id = review.user_id
        # No actor: the app shows it as coming from MusicRANT itself.
        session.add(Notification(recipient_id=recipient_id, type=NotificationType.POST_REMOVED,
                                 target_review_id=review_id, count=1, recent_actor_ids=[], is_read=False))
        prefs = await get_or_create_settings(session, recipient_id)
        push_ok = prefs.push_enabled
        await session.commit()

    in_app = False
    try:
        in_app = await realtime.get_presence(recipient_id) is not None
        if in_app:
            await realtime.publish(recipient_id, {
                "type": realtime.EV_NOTIFICATION,
                "kind": NotificationType.POST_REMOVED.value.lower(),
                "target_review_id": review_id,
                "text": POST_REMOVED_BODY,
                "actor": None,
            })
    except Exception:
        logger.warning("live post-removed notice failed for user %s", recipient_id, exc_info=True)
    if push_ok and not in_app:
        await _push_from_worker(recipient_id, POST_REMOVED_TITLE, POST_REMOVED_BODY,
                                {"type": "post_removed", "target_review_id": review_id})


# Staff notices (D9): every admin and superuser, in the app (feed row, plus a live banner or a
# push) and by email to STAFF_ALERT_EMAIL, in case the app is what's broken.

def enqueue_contributor_review_alert(user_id: int, resolves: int) -> None:
    run_bg(notify_contributor_review.apply_async, args=[user_id, resolves], queue="high_priority")


def enqueue_quota_warning(resolves: int) -> None:
    run_bg(notify_quota_warning.apply_async, args=[resolves], queue="high_priority")


@celery_app.task(name="app.workers.notification_tasks.notify_contributor_review")
def notify_contributor_review(user_id: int, resolves: int) -> None:
    run_async(_notify_contributor_review(user_id, resolves))


@celery_app.task(name="app.workers.notification_tasks.notify_quota_warning")
def notify_quota_warning(resolves: int) -> None:
    run_async(_notify_quota_warning(resolves))


async def _staff_ids(session) -> list[int]:
    from sqlalchemy import select
    from app.models.user import UserRole
    return list((await session.scalars(select(User.id).where(
        User.role.in_((UserRole.ADMIN, UserRole.SUPERUSER)), User.is_active.is_(True),
    ))).all())


async def _notify_contributor_review(user_id: int, resolves: int) -> None:
    from app.integrations.email import send_staff_alert_email

    async with async_session_factory() as session:
        user = await session.get(User, user_id)
        if user is None:
            return
        name = user.display_name or user.username
        staff = await _staff_ids(session)
        for sid in staff:
            # coalesces: "A and 2 others passed the daily video limit"
            await record_notification(session, sid, NotificationType.CONTRIBUTOR_REVIEW, None, user_id)
        await session.commit()
    title = "Video limit reached"
    body = f"@{user.username} added {resolves} new videos today and is waiting for review."
    await _staff_out(staff, NotificationType.CONTRIBUTOR_REVIEW, title, body, actor=user, actor_name=name)
    await send_staff_alert_email(
        f"@{user.username} passed the daily video limit",
        f"{name} (@{user.username}, id {user.id}) resolved {resolves} new YouTube videos today. "
        f"They can add up to {settings.YT_RESOLVE_HARD_LIMIT} before they are paused; approving them "
        f"raises their limit to {settings.YT_RESOLVE_TRUSTED_LIMIT} a day.",
    )


async def _notify_quota_warning(resolves: int) -> None:
    from app.integrations.email import send_staff_alert_email
    from app.models.social import Notification

    async with async_session_factory() as session:
        staff = await _staff_ids(session)
        for sid in staff:
            session.add(Notification(recipient_id=sid, type=NotificationType.QUOTA_WARNING,
                                     target_review_id=None, count=1, recent_actor_ids=[], is_read=False))
        await session.commit()
    title = "YouTube quota running low"
    body = (f"{resolves} of today's YouTube lookups are used. Adding videos pauses for everyone "
            f"at {settings.YT_RESOLVE_GLOBAL_STOP} until midnight Pacific.")
    await _staff_out(staff, NotificationType.QUOTA_WARNING, title, body, actor=None, actor_name="")
    await send_staff_alert_email(title, body)


async def _staff_out(staff: list[int], ntype: NotificationType, title: str, body: str,
                     *, actor: User | None, actor_name: str) -> None:
    kind = ntype.value.lower()
    for sid in staff:
        try:
            if await realtime.get_presence(sid) is not None:
                await realtime.publish(sid, {
                    "type": realtime.EV_NOTIFICATION, "kind": kind, "target_review_id": None,
                    "text": body,
                    "actor": None if actor is None else {
                        "id": actor.id, "username": actor.username,
                        "display_name": actor_name, "profile_picture": actor.profile_picture,
                        "subscription_tier": actor.subscription_tier.value,
                    },
                })
            else:
                # System notice for staff: ignores the social toggles, like POST_REMOVED.
                await _push_from_worker(sid, title, body, {"type": kind})
        except Exception:
            logger.warning("staff notice %s failed for %s", kind, sid, exc_info=True)
