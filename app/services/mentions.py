"""@-mention resolution + row reconciliation for posts/reviews.

The client resolves each @ to a user_id at compose time and sends {user_id, offset,
length}; the server validates (exists, not blocked, mention_policy allows) and stores
ReviewMention rows. A disallowed mention is simply dropped (the raw text stays, rendered
as plain text by the client). Notifications fire only for newly-added mentions.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.social import ReviewMention
from app.models.user import MentionPolicy, User, UserSettings
from app.services.relationships import follows, is_blocked_either


@dataclass
class ResolvedMention:
    user_id: int
    offset: int
    length: int


async def _mention_policy(db: AsyncSession, user_id: int) -> MentionPolicy:
    pol = await db.scalar(select(UserSettings.mention_policy).where(UserSettings.user_id == user_id))
    return pol or MentionPolicy.EVERYONE


async def _policy_allows(db: AsyncSession, target_id: int, author_id: int, policy: MentionPolicy) -> bool:
    if policy == MentionPolicy.NOBODY:
        return False
    if policy == MentionPolicy.FOLLOWING:
        return await follows(db, target_id, author_id)  # target must follow the mentioner
    return True  # EVERYONE


async def resolve_mentions(db: AsyncSession, author: User, refs) -> list[ResolvedMention]:
    """Validate client-supplied mention refs into storable mentions (deduped, capped)."""
    out: list[ResolvedMention] = []
    seen: set[int] = set()
    for ref in refs or []:
        uid = ref.user_id
        if uid == author.id or uid in seen:
            continue
        seen.add(uid)
        target = await db.get(User, uid)
        if target is None or not target.is_active or target.deleted_at or target.is_suspended:
            continue
        if await is_blocked_either(db, author.id, uid):
            continue
        policy = await _mention_policy(db, uid)
        if not await _policy_allows(db, uid, author.id, policy):
            continue
        out.append(ResolvedMention(uid, ref.offset, ref.length))
        if len(out) >= settings.MENTION_MAX_PER_POST:
            break
    return out


async def sync_review_mentions(
    db: AsyncSession, review, author: User, refs, *, exclude_notify: frozenset[int] = frozenset()
) -> list[int]:
    """Reconcile a review's ReviewMention rows against the resolved refs. Returns the
    user_ids to notify: only newly-added mentions, minus `exclude_notify` (e.g. a reply's
    parent author, who already gets a reply notification)."""
    resolved = await resolve_mentions(db, author, refs)
    wanted = {r.user_id: r for r in resolved}

    existing = (await db.execute(
        select(ReviewMention).where(ReviewMention.review_id == review.id)
    )).scalars().all()
    existing_ids = {m.mentioned_user_id for m in existing}

    for m in existing:
        kept = wanted.get(m.mentioned_user_id)
        if kept is None:
            await db.delete(m)
        else:  # text may have shifted on edit
            m.offset, m.length = kept.offset, kept.length

    for uid, r in wanted.items():
        if uid not in existing_ids:
            db.add(ReviewMention(review_id=review.id, mentioned_user_id=uid,
                                 offset=r.offset, length=r.length))

    return [uid for uid in wanted if uid not in existing_ids and uid not in exclude_notify]
