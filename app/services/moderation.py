"""Shared logic behind the admin tools: suspensions, the audit log, and premium provenance.

Kept out of the routers so the same rules apply wherever they're used (a suspension lifted by
`get_current_user` has to behave exactly like one lifted from the admin screen).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.moderation import AdminAction
from app.models.user import SubscriptionStatus, User

# The durations the admin UI offers. These mirror what the mainstream platforms settled on
# (Reddit 1/3/7/30 + permanent, TikTok 24/48/72h, X 12h/7d): short enough to be a warning,
# long enough to matter, with permanent reserved for the deliberate case.
SUSPENSION_DURATIONS: dict[str, int | None] = {
    "24h": 24,
    "3d": 24 * 3,
    "7d": 24 * 7,
    "30d": 24 * 30,
    "permanent": None,
}


def suspension_expiry(duration: str) -> datetime | None:
    """Absolute expiry for a duration key. None = permanent (until an admin lifts it)."""
    hours = SUSPENSION_DURATIONS[duration]
    if hours is None:
        return None
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def apply_suspension(
    user: User, admin_id: int, duration: str, reason: str | None
) -> datetime | None:
    """Suspend [user]. Caller commits and revokes their sessions."""
    now = datetime.now(timezone.utc)
    user.is_suspended = True
    user.suspended_at = now
    user.suspended_until = suspension_expiry(duration)
    user.suspension_reason = reason
    user.suspended_by_id = admin_id
    return user.suspended_until


def clear_suspension(user: User) -> None:
    """Lift a suspension and wipe its metadata, whether an admin or the clock ended it."""
    user.is_suspended = False
    user.suspended_until = None
    user.suspended_at = None
    user.suspension_reason = None
    user.suspended_by_id = None


def suspension_expired(user: User) -> bool:
    """True when a timed suspension is up. A permanent one (no until) never expires."""
    if not user.is_suspended or user.suspended_until is None:
        return False
    until = user.suspended_until
    if until.tzinfo is None:  # a naive column read still has to compare safely
        until = until.replace(tzinfo=timezone.utc)
    return until <= datetime.now(timezone.utc)


async def usernames(db: AsyncSession, ids) -> dict[int, str]:
    """id -> username for the handful of actors referenced by a page of admin rows."""
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    rows = await db.execute(select(User.id, User.username).where(User.id.in_(wanted)))
    return {uid: name for uid, name in rows.all()}


def log_action(
    db: AsyncSession,
    admin_id: int | None,
    action: str,
    target_type: str,
    target_id: int,
    detail: str | None = None,
) -> None:
    """Queue an audit row. Added to the session; the caller's commit persists it."""
    db.add(AdminAction(
        admin_id=admin_id, action=action, target_type=target_type,
        target_id=target_id, detail=detail,
    ))


# How a user came by their premium tier. The admin list shows this next to every subscriber so
# a comp is never mistaken for revenue.
PREMIUM_SOURCE_LABELS = {
    "none": "Free",
    "trial": "Free trial",
    "admin_free": "Free (admin)",
    "founder_rate": "Founder rate",
    "paid_discount": "Discounted",
    "paid_full": "Full price",
}


def premium_source(user: User) -> str:
    """Which of the PREMIUM_SOURCE_LABELS keys describes this user's entitlement."""
    status = user.subscription_status
    if status == SubscriptionStatus.COMPED:
        return "admin_free"
    if status == SubscriptionStatus.TRIALING:
        return "trial"
    if status == SubscriptionStatus.ACTIVE:
        if user.is_founder:
            return "founder_rate"
        if user.purchase_offer_code:
            return "paid_discount"
        return "paid_full"
    return "none"
