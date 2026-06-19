"""Shared "popular" ranking for review and reply lists.

score = popularity_score * tier_factor * follow_factor * top_affinity_factor

Premium authors get a small thumb on the scale (LOUD < DEAFENING); authors the viewer
follows are lifted, and the viewer's top-affinity accounts more so. Strangers keep their raw
popularity, so the list stays mixed rather than an echo chamber. Context (followed set, top
affinity, author tiers) is prefetched in batched queries - no N+1.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.feed import UserAffinity
from app.models.social import Review
from app.models.user import SubscriptionTier, User, user_follows
from app.services.affinity import decayed_score_sql

_TIER_BOOST = {
    SubscriptionTier.BASIC: settings.REVIEW_BOOST_LOUD,
    SubscriptionTier.PRO: settings.REVIEW_BOOST_DEAFENING,
}


def boosted_score(
    popularity: float, tier: SubscriptionTier | None, is_followed: bool, is_top_affinity: bool
) -> float:
    factor = _TIER_BOOST.get(tier, 1.0)
    if is_followed:
        factor *= settings.REVIEW_BOOST_FOLLOW
    if is_top_affinity:
        factor *= settings.REVIEW_BOOST_TOP_AFFINITY
    return popularity * factor


async def _viewer_context(
    db: AsyncSession, viewer_id: int | None, author_ids: set[int]
) -> tuple[set[int], set[int]]:
    """(followed-among-authors, top-affinity-among-authors) for the viewer."""
    if not viewer_id or not author_ids:
        return set(), set()
    followed = set((await db.execute(
        select(user_follows.c.followed_id).where(
            user_follows.c.follower_id == viewer_id,
            user_follows.c.followed_id.in_(author_ids),
        )
    )).scalars().all())
    top = set((await db.execute(
        select(UserAffinity.user_b).where(UserAffinity.user_a == viewer_id)
        .order_by(decayed_score_sql().desc()).limit(settings.FEED_TOP_AFFINITY_USERS)
    )).scalars().all())
    return followed, top & author_ids


async def rank_reviews(
    db: AsyncSession, reviews: list[Review], viewer_id: int | None
) -> list[Review]:
    """Sort the given reviews by the boosted popularity score, highest first."""
    if not reviews:
        return []
    author_ids = {r.user_id for r in reviews}
    followed, top = await _viewer_context(db, viewer_id, author_ids)
    tiers = dict((await db.execute(
        select(User.id, User.subscription_tier).where(User.id.in_(author_ids))
    )).all())

    def key(r: Review):
        score = boosted_score(
            r.popularity_score, tiers.get(r.user_id),
            r.user_id in followed, r.user_id in top,
        )
        return (score, r.popularity_score, r.date_created)

    return sorted(reviews, key=key, reverse=True)
