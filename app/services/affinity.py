"""User-to-user and user-to-artist affinity maintenance for the feed.

User affinity is a directed EMA updated synchronously in the interaction transaction
(a single-row upsert, cheap). Artist affinity needs per-user aggregates over a whole
catalog, so it's recomputed off-request on the normal Celery queue after a review lands.
"""
from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.feed import UserAffinity


async def bump_user_affinity(db: AsyncSession, user_a: int, user_b: int, weight: float) -> None:
    """Fold one interaction by user_a toward user_b into the directed EMA
    (score = (1-alpha)*old + alpha*weight). Upserts in the caller's transaction; no commit.
    Weights: like=1 / repost=3 / comment=4 (see config). No-op for self-interaction."""
    if user_a == user_b:
        return
    alpha = settings.AFFINITY_EMA_ALPHA
    seed = alpha * weight  # value for a brand-new pair (old score == 0)
    stmt = pg_insert(UserAffinity).values(user_a=user_a, user_b=user_b, score=seed)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_user_affinity_pair",
        set_={"score": (1 - alpha) * UserAffinity.score + seed},
    )
    await db.execute(stmt)
