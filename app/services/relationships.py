"""Block / mute / follow lookups shared by the interaction guard, notifications, feed and read paths."""
from __future__ import annotations

from sqlalchemy import and_, exists, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import UserBlock, UserMute, user_follows


async def is_blocked_either(db: AsyncSession, a: int, b: int) -> bool:
    """True if a blocked b or b blocked a (block is mutually severing)."""
    return bool(await db.scalar(
        select(exists().where(or_(
            and_(UserBlock.blocker_id == a, UserBlock.blocked_id == b),
            and_(UserBlock.blocker_id == b, UserBlock.blocked_id == a),
        )))
    ))


def hidden_user_ids_select(viewer_id: int):
    """Users the viewer shouldn't come across: blocked either way, or muted by the viewer."""
    return union(
        select(UserBlock.blocked_id).where(UserBlock.blocker_id == viewer_id),
        select(UserBlock.blocker_id).where(UserBlock.blocked_id == viewer_id),
        select(UserMute.muted_id).where(UserMute.muter_id == viewer_id),
    )


async def hidden_user_ids(db: AsyncSession, viewer_id: int | None) -> set[int]:
    if viewer_id is None:
        return set()
    return set((await db.execute(hidden_user_ids_select(viewer_id))).scalars().all())


async def is_muting(db: AsyncSession, muter: int, muted: int) -> bool:
    return bool(await db.scalar(
        select(exists().where(UserMute.muter_id == muter, UserMute.muted_id == muted))
    ))


async def follows(db: AsyncSession, follower: int, followed: int) -> bool:
    return bool(await db.scalar(
        select(exists().where(
            user_follows.c.follower_id == follower,
            user_follows.c.followed_id == followed,
        ))
    ))
