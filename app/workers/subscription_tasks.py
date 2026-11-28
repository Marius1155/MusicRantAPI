"""Daily jobs (Celery Beat): expire time-boxed admin comps, and paid subs whose expiry
webhook never came.

Lifetime comps have subscription_expires_at = NULL and are never swept; only
comps with a past expiry are downgraded back to free. Store-driven subs are
handled by the RevenueCat webhook; the lapsed-paid sweep is only its safety net.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.redis import mark_once
from app.integrations.email import send_trial_ending_email
from app.models.user import SubscriptionStatus, SubscriptionTier, User
from app.services import moderation
from app.workers.celery_app import celery_app, run_async
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)

# Marker lives a few days so a milestone is sent at most once even across reruns.
_REMINDER_MARKER_TTL = 4 * 24 * 3600


@celery_app.task(name="app.workers.subscription_tasks.expire_comped_subscriptions")
def expire_comped_subscriptions() -> None:
    run_async(_expire_comped_subscriptions())


async def _expire_comped_subscriptions() -> None:
    now = datetime.now(timezone.utc)
    async with async_session_factory() as session:
        result = await session.execute(
            select(User).where(
                User.subscription_status == SubscriptionStatus.COMPED,
                User.subscription_expires_at.is_not(None),
                User.subscription_expires_at < now,
            )
        )
        users = result.scalars().all()

        for user in users:
            user.subscription_tier = SubscriptionTier.FREE
            user.subscription_status = SubscriptionStatus.NONE
            user.subscription_expires_at = None
            user.comped_by_id = None
            user.comped_at = None
            user.comp_reason = None

        if users:
            await session.commit()
            for user in users:
                try:
                    enqueue_push(
                        user.id, "Premium ended",
                        "Your complimentary premium access has ended.",
                        {"type": "comp_revoked"},
                    )
                except Exception:  # pragma: no cover - fire-and-forget
                    logger.warning("comp-expiry push failed for user %s", user.id)
            logger.info("Expired %d comped subscription(s)", len(users))


@celery_app.task(name="app.workers.subscription_tasks.expire_lapsed_paid_subscriptions")
def expire_lapsed_paid_subscriptions() -> None:
    run_async(_expire_lapsed_paid_subscriptions())


async def _expire_lapsed_paid_subscriptions(now: datetime | None = None, session=None) -> list[int]:
    """Safety net for a lost RevenueCat EXPIRATION webhook (D8): a paid or trial sub whose
    period ended more than SUBSCRIPTION_EXPIRY_GRACE_DAYS ago drops to free. A renewal
    always moves subscription_expires_at forward, so a live sub never matches."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=settings.SUBSCRIPTION_EXPIRY_GRACE_DAYS)
    query = select(User).where(
        User.subscription_status.in_((SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING)),
        User.subscription_expires_at.is_not(None),
        User.subscription_expires_at < cutoff,
    )
    if session is None:
        async with async_session_factory() as session:
            return await _drop_lapsed(session, query)
    return await _drop_lapsed(session, query)


async def _drop_lapsed(session, query) -> list[int]:
    users = (await session.execute(query)).scalars().all()
    for user in users:
        user.subscription_tier = SubscriptionTier.FREE
        user.subscription_status = SubscriptionStatus.NONE
        user.subscription_expires_at = None
    if users:
        await session.commit()
        # Each one means a webhook never arrived: worth noticing.
        logger.warning("Dropped %d paid subscription(s) past expiry with no EXPIRATION webhook: %s",
                       len(users), [u.id for u in users])
    return [u.id for u in users]


@celery_app.task(name="app.workers.subscription_tasks.notify_expiring_trials")
def notify_expiring_trials() -> None:
    run_async(_notify_expiring_trials())


async def _notify_expiring_trials() -> None:
    """Remind trialing users 2 days and 1 day before their DEAFENING trial ends (email + push).
    Deduped per (user, milestone) via a Redis one-shot marker so a daily rerun never double-sends."""
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=2)
    async with async_session_factory() as session:
        result = await session.execute(
            select(User).where(
                User.subscription_status == SubscriptionStatus.TRIALING,
                User.subscription_expires_at.is_not(None),
                User.subscription_expires_at > now,
                User.subscription_expires_at <= horizon,
                User.is_active.is_(True),
            )
        )
        # Snapshot what we need; sends happen outside the DB session (no conn held during HTTP).
        targets = [(u.id, u.email, u.subscription_expires_at) for u in result.scalars().all()]

    sent = 0
    for user_id, email, expires_at in targets:
        days_left = 1 if expires_at - now <= timedelta(days=1) else 2
        if not await mark_once(f"trialreminder:{user_id}:{days_left}d", _REMINDER_MARKER_TTL):
            continue  # already reminded for this milestone
        when = "tomorrow" if days_left == 1 else f"in {days_left} days"
        try:
            enqueue_push(
                user_id, "Your free trial is ending",
                f"Your DEAFENING free trial ends {when}. Stay subscribed to keep your premium features.",
                {"type": "trial_ending", "days_left": days_left},
            )
        except Exception:  # pragma: no cover - fire-and-forget
            logger.warning("trial-ending push failed for user %s", user_id)
        try:
            await send_trial_ending_email(email, days_left)
        except Exception:  # pragma: no cover - best-effort
            logger.warning("trial-ending email failed for user %s", user_id)
        sent += 1

    if sent:
        logger.info("Sent %d trial-ending reminder(s)", sent)


@celery_app.task(name="app.workers.subscription_tasks.lift_expired_suspensions")
def lift_expired_suspensions() -> None:
    run_async(_lift_expired_suspensions())


async def _lift_expired_suspensions() -> None:
    """Clear timed suspensions whose window has passed.

    get_current_user already lifts one the moment its owner comes back, so this exists for the
    users who don't: without it a served-out suspension sits in the admin lists forever.
    """
    now = datetime.now(timezone.utc)
    async with async_session_factory() as session:
        result = await session.execute(
            select(User).where(
                User.is_suspended.is_(True),
                User.suspended_until.is_not(None),
                User.suspended_until <= now,
            )
        )
        users = result.scalars().all()
        for user in users:
            moderation.clear_suspension(user)
        if users:
            await session.commit()
            for user in users:
                try:
                    enqueue_push(
                        user.id, "Your account is back",
                        "Your suspension has ended. Welcome back.",
                        {"type": "account_unsuspended"},
                    )
                except Exception:  # pragma: no cover - fire-and-forget
                    logger.warning("unsuspend push failed for user %s", user.id)
            logger.info("Lifted %d expired suspension(s)", len(users))
