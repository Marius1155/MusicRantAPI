"""User-to-user and user-to-artist affinity maintenance for the feed.

User affinity is a directed, additive, time-decayed score updated synchronously in the
interaction transaction (a single-row upsert, cheap). On each interaction the stored value is
decayed by the elapsed time since the pair's last interaction, then the new event's weight is
added; it's decayed again on read so pairs that go cold fade without any background sweep.
Artist affinity needs per-user aggregates over a whole catalog, so it's recomputed off-request
on the normal Celery queue after a review lands.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.feed import UserAffinity

_LN2 = math.log(2.0)


def _lambda() -> float:
    """Decay constant (per second): ln2 / half-life."""
    return _LN2 / (settings.AFFINITY_HALFLIFE_DAYS * 86400.0)


def decayed_score_sql():
    """SQL expression for the time-decayed affinity score, for ORDER BY / WHERE on reads."""
    return UserAffinity.score * func.exp(
        -_lambda() * func.extract("epoch", func.now() - UserAffinity.updated_at)
    )


def decayed_score(score: float, updated_at: datetime, now: datetime | None = None) -> float:
    """Decay a stored score by the time elapsed since `updated_at` (Python side)."""
    now = now or datetime.now(timezone.utc)
    dt = (now - updated_at).total_seconds()
    if dt <= 0:
        return score
    return score * math.exp(-_lambda() * dt)


def affinity_multiplier(decayed: float) -> float:
    """Saturating squash of a (decayed) affinity score into a ranking multiplier:
    1 + K * s/(s+C), bounded in [1, 1+K] so a burst lifts content without runaway."""
    if decayed <= 0:
        return 1.0
    return 1.0 + settings.AFFINITY_MULT_K * decayed / (decayed + settings.AFFINITY_MULT_C)


async def bump_user_affinity(db: AsyncSession, user_a: int, user_b: int, weight: float) -> None:
    """Fold one interaction by user_a toward user_b into the additive, time-decayed score
    (score = score*exp(-lambda*dt) + weight, dt since this pair's last interaction). Upserts in
    the caller's transaction; no commit. Weights: like=1 / repost=3 / comment=4 (see config).
    No-op for self-interaction."""
    if user_a == user_b:
        return
    decay = func.exp(-_lambda() * func.extract("epoch", func.now() - UserAffinity.updated_at))
    stmt = pg_insert(UserAffinity).values(user_a=user_a, user_b=user_b, score=weight)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_user_affinity_pair",
        set_={"score": UserAffinity.score * decay + weight, "updated_at": func.now()},
    )
    await db.execute(stmt)
