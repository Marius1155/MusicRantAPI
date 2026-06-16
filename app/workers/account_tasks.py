"""Daily job (Celery Beat): purge PII from soft-deleted accounts (GDPR).

Once a deleted account is past the grace window we strip its personal data but
keep the row as a tombstone, so reviews/posts stay referentially intact.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.core.config import settings
from app.core.database import async_session_factory
from app.integrations.cloudinary_uploads import destroy_image, destroy_media, public_id_for
from app.models.messaging import Message, MessageType
from app.models.user import User
from app.services.profile_colors import COMPANION_FIELDS
from app.utils.colors import COLOR_FIELDS
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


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
                # username is the cheap marker that this row hasn't been purged yet.
                User.username.not_like("deleted_%"),
            )
        )
        users = result.scalars().all()

        for user in users:
            # Delete their images (best-effort; logs on failure, doesn't raise).
            await destroy_image(public_id_for("profile", user.id))
            await destroy_image(public_id_for("banner", user.id))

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
                rt = "image" if mtype == MessageType.IMAGE else "video" if mtype == MessageType.VIDEO else None
                if rt:
                    await destroy_media(public_id, rt)
            await session.execute(
                update(Message).where(Message.sender_id.in_(ids))
                .values(is_deleted=True, text=None, media_url=None, public_id=None)
            )
            await session.commit()
            logger.info("Purged PII from %d deleted account(s)", len(users))
