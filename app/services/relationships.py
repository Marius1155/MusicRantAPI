"""Block / mute / follow lookups shared by the interaction guard, notifications, and (later) the feed."""
from __future__ import annotations

from sqlalchemy import and_, exists, or_, select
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
