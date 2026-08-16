"""Atomic updates for the denormalized counts (likes, reposts, comments, bookmarks, follows).

`row.count += 1` on a loaded ORM object is a read-modify-write: two concurrent requests both
read N and both write N+1, so one increment is lost and the cached count drifts below the
membership tables. Doing the arithmetic in SQL makes Postgres serialize it on the row lock,
and keeps the lock held only for the statement rather than the whole transaction.
"""
from __future__ import annotations

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.social import Review
from app.models.user import User
from app.services.popularity import review_hot_score_sql

# Counters that feed a review's popularity_score, so a bump has to rescore in the same statement.
_SCORED = {"likes_count", "reposts_count", "comments_count"}


def _shifted(column, delta: int):
    """column + delta, floored at 0 so a double-decrement can't go negative."""
    return column + delta if delta > 0 else func.greatest(column + delta, 0)


async def bump_review_counter(db: AsyncSession, review_id: int, column, delta: int) -> None:
    """Move one of a review's counters by delta, rescoring popularity in the same UPDATE."""
    new_value = _shifted(column, delta)
    values = {column.key: new_value}
    if column.key in _SCORED:
        values["popularity_score"] = review_hot_score_sql(**{column.key: new_value})
    await db.execute(update(Review).where(Review.id == review_id).values(**values))


async def bump_follow_counts(db: AsyncSession, follower_id: int, followed_id: int, delta: int) -> None:
    """Move both sides of a follow edge.

    Rows are locked in user-id order, not follower-then-followed: blocking unfollows both
    directions in one transaction, so a mutual follow/block racing the opposite direction
    would otherwise grab the two rows in opposite orders and deadlock.
    """
    sides = sorted(
        [(follower_id, User.following_count), (followed_id, User.followers_count)],
        key=lambda pair: pair[0],
    )
    for user_id, column in sides:
        await db.execute(
            update(User).where(User.id == user_id).values(**{column.key: _shifted(column, delta)})
        )
