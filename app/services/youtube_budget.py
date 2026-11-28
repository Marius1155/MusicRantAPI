"""YouTube Data API budget for /youtube/resolve (audit D9).

Counted per Pacific day, because that is when Google resets the quota. Only calls that
really reach YouTube count: a video already in the catalog is answered from our row, and a
recently resolved one from a one-day cache.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import redis as core_redis
from app.core.config import settings
from app.models.social import ContributorReview
from app.models.user import User

PACIFIC = ZoneInfo("America/Los_Angeles")
_COUNTER_TTL = 2 * 86400


class ResolveRefused(Exception):
    """The user, or the whole app, is out of YouTube budget for today."""


def quota_day(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(PACIFIC).date()


def _user_key(day: date, user_id: int) -> str:
    return f"ytresolve:{day.isoformat()}:u{user_id}"


def _global_key(day: date) -> str:
    return f"ytresolve:{day.isoformat()}:all"


def user_cap(user: User) -> int:
    return settings.YT_RESOLVE_TRUSTED_LIMIT if user.trusted_contributor_at else settings.YT_RESOLVE_HARD_LIMIT


async def cached_metadata(video_id: str) -> dict | None:
    raw = await core_redis.redis.get(f"ytmeta:{video_id}")
    return json.loads(raw) if raw else None


async def cache_metadata(video_id: str, meta: dict) -> None:
    await core_redis.redis.set(f"ytmeta:{video_id}", json.dumps(meta), ex=settings.YT_METADATA_CACHE_SEC)


async def reserve(user: User) -> tuple[int, int]:
    """Count one YouTube call for [user] and the app, or raise ResolveRefused. Counting first
    and handing the unit back on refusal keeps the limits exact under concurrency."""
    day = quota_day()
    ukey, gkey = _user_key(day, user.id), _global_key(day)
    r = core_redis.redis
    async with r.pipeline(transaction=True) as pipe:
        pipe.incr(ukey)
        pipe.expire(ukey, _COUNTER_TTL)
        pipe.incr(gkey)
        pipe.expire(gkey, _COUNTER_TTL)
        mine, everyone = (await pipe.execute())[0::2]
    if everyone > settings.YT_RESOLVE_GLOBAL_STOP or mine > user_cap(user):
        async with r.pipeline(transaction=True) as pipe:
            pipe.decr(ukey)
            pipe.decr(gkey)
            await pipe.execute()
        if everyone > settings.YT_RESOLVE_GLOBAL_STOP:
            raise ResolveRefused("Adding videos is paused until tomorrow. Thanks for your patience!")
        if user.trusted_contributor_at:
            raise ResolveRefused("You've reached today's limit for adding videos. It resets tomorrow.")
        raise ResolveRefused(
            "You've added a lot of videos today, thanks! We're taking a quick look, "
            "and you'll be able to add more soon."
        )
    return mine, everyone


async def resolves_today(user_ids: list[int]) -> dict[int, int]:
    if not user_ids:
        return {}
    day = quota_day()
    values = await core_redis.redis.mget([_user_key(day, uid) for uid in user_ids])
    return {uid: int(v or 0) for uid, v in zip(user_ids, values)}


async def flag_for_review(db: AsyncSession, user_id: int) -> bool:
    """Record that [user_id] passed the soft limit today. True only the first time."""
    inserted = await db.scalar(
        pg_insert(ContributorReview)
        .values(user_id=user_id, day=quota_day())
        .on_conflict_do_nothing(constraint="uq_contributor_review_user_day")
        .returning(ContributorReview.id)
    )
    await db.commit()
    return inserted is not None
