"""Account lifecycle jobs (Celery Beat).

`delete_account` / `delete_pending_accounts` finish a user's own deletion (immediate, no
grace period; services/account_deletion). The API does it inline; these are the retry and
the safety net.
`purge_deleted_accounts` strips PII from accounts *staff* closed, past the grace window
(staff closures stay reversible for that long), keeping the row as a tombstone.
`prune_unverified_accounts` hard-deletes signups that were never verified, freeing the
username and email they were holding.
`prune_refresh_tokens` drops expired refresh tokens and claimed ones past their grace window.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update

from app.core.config import settings
from app.core.database import async_session_factory
from app.core import refresh_tokens
from app.search import indexing
from app.integrations import s3_media
from app.models.messaging import Message, MessageType
from app.models.user import ProfileFavorite, User
from app.services.profile_colors import COMPANION_FIELDS
from app.utils.colors import COLOR_FIELDS
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


def enqueue_account_deletion(user_id: int) -> None:
    from app.core.tasks import run_bg
    run_bg(delete_account.apply_async, args=[user_id], queue="normal")


@celery_app.task(name="app.workers.account_tasks.delete_account")
def delete_account(user_id: int) -> None:
    run_async(_delete_account(user_id))


async def _delete_account(user_id: int) -> None:
    from app.services.account_deletion import delete_account_data
    async with async_session_factory() as session:
        await delete_account_data(session, user_id)


@celery_app.task(name="app.workers.account_tasks.delete_pending_accounts")
def delete_pending_accounts() -> None:
    run_async(_delete_pending_accounts())


async def _delete_pending_accounts() -> None:
    """Self-deleted accounts whose deletion didn't finish (deploy mid-request, an error)."""
    from app.services.account_deletion import PLACEHOLDER_USERNAME, delete_account_data
    async with async_session_factory() as session:
        ids = (await session.scalars(select(User.id).where(
            User.deleted_at.is_not(None), User.closed_by_id.is_(None),
            User.username != PLACEHOLDER_USERNAME,
        ).limit(50))).all()
    for uid in ids:
        try:
            async with async_session_factory() as session:
                await delete_account_data(session, uid)
        except Exception:
            logger.exception("account deletion retry failed for %s", uid)


@celery_app.task(name="app.workers.account_tasks.purge_deleted_accounts")
def purge_deleted_accounts() -> None:
    run_async(_purge_deleted_accounts())


async def _purge_deleted_accounts() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.ACCOUNT_DELETION_GRACE_DAYS)
    async with async_session_factory() as session:
        result = await session.execute(
            select(User).where(
                User.deleted_at.is_not(None),
                User.deleted_at < cutoff,
                User.closed_by_id.is_not(None),  # a user's own deletion is immediate
                # username is the cheap marker that this row hasn't been purged yet.
                User.username.not_like("deleted_%"),
            )
        )
        users = result.scalars().all()

        for user in users:
            # Delete their images (best-effort; logs on failure, doesn't raise).
            # Everything under users/{id}: picture, banner, and profile-design images.
            await s3_media.delete_media(f"users/{user.id}")

            user.email = f"deleted_{user.id}@deleted.invalid"
            user.username = f"deleted_{user.id}"
            user.display_name = None
            user.hashed_password = None
            user.google_sub = None
            user.apple_sub = None
            user.bio = ""
            user.pronouns = ""
            user.profile_picture = None
            user.banner_picture = None
            for field in COLOR_FIELDS:
                setattr(user, f"profile_picture_{field}", "")
                setattr(user, f"banner_picture_{field}", "")
                setattr(user, f"custom_{field}", "")
            for comp in COMPANION_FIELDS:
                setattr(user, f"recommended_{comp}", "")
            user.profile_design = None  # can hold their own text (stickers) and image URLs
            user.search_text = ""
            user.is_active = False

        if users:
            ids = [u.id for u in users]
            # Destroy their message media assets, then scrub the message content (kept as
            # deleted tombstones so threads stay intact).
            media = (await session.execute(
                select(Message.public_id, Message.message_type)
                .where(Message.sender_id.in_(ids), Message.public_id.is_not(None))
            )).all()
            for public_id, mtype in media:
                if mtype not in (MessageType.IMAGE, MessageType.VIDEO):
                    continue
                # Someone may have forwarded this into a conversation of their own; the
                # object stays until the last message referencing it is gone.
                still_referenced = await session.scalar(
                    select(Message.id).where(
                        Message.public_id == public_id,
                        Message.sender_id.notin_(ids),
                        Message.is_deleted.is_(False),
                    ).limit(1)
                )
                if still_referenced is None:
                    await s3_media.delete_media(public_id)
            await session.execute(delete(ProfileFavorite).where(ProfileFavorite.user_id.in_(ids)))
            await session.execute(
                update(Message).where(Message.sender_id.in_(ids))
                .values(is_deleted=True, text=None, media_url=None, public_id=None)
            )
            await session.commit()
            logger.info("Purged PII from %d deleted account(s)", len(users))


# How many rows one prune pass deletes per statement. A signup flood can leave a lot of
# these behind, so the work is chunked rather than done in one long transaction.
_PRUNE_BATCH = 1000


@celery_app.task(name="app.workers.account_tasks.prune_unverified_accounts")
def prune_unverified_accounts() -> None:
    run_async(_prune_unverified_accounts())


async def _prune_unverified_accounts() -> None:
    """Delete signups that never verified, so squatted usernames/emails come back.

    A never-verified password signup is issued no tokens (see auth.verify_email), so it
    cannot have posted, followed or messaged anything - nothing of value is lost, and every
    FK pointing at users is CASCADE or SET NULL, so the delete cannot fail on a constraint.

    Social accounts are excluded: `_social_login` sets is_verified from the provider, so an
    unverified row with a google_sub/apple_sub is a real, reachable account whose provider
    simply did not assert the email. Soft-deleted rows are left to purge_deleted_accounts.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.UNVERIFIED_ACCOUNT_GRACE_HOURS)
    total = 0
    async with async_session_factory() as session:
        while True:
            ids = (await session.execute(
                select(User.id).where(
                    User.is_verified.is_(False),
                    User.created_at < cutoff,
                    User.deleted_at.is_(None),
                    User.google_sub.is_(None),
                    User.apple_sub.is_(None),
                ).limit(_PRUNE_BATCH)
            )).scalars().all()
            if not ids:
                break
            await session.execute(delete(User).where(User.id.in_(ids)))
            await session.commit()
            # The rows are gone, so their search documents must go too - sync_users resolves
            # a missing row to a removal. Without this the index keeps profiles for accounts
            # that no longer exist, and a signup flood would leave that junk behind
            # permanently even though Postgres was cleaned up.
            await indexing.best_effort(indexing.sync_users(session, ids))
            total += len(ids)
            if len(ids) < _PRUNE_BATCH:
                break
    if total:
        logger.info("Pruned %d unverified account(s) older than %dh",
                    total, settings.UNVERIFIED_ACCOUNT_GRACE_HOURS)


@celery_app.task(name="app.workers.account_tasks.prune_refresh_tokens")
def prune_refresh_tokens() -> None:
    run_async(_prune_refresh_tokens())


async def _prune_refresh_tokens() -> None:
    removed = await refresh_tokens.prune_refresh_tokens()
    logger.info("pruned %d refresh tokens", removed)
