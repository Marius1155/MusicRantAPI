"""D8 safety net: a paid sub more than 3 days past its expiry with no EXPIRATION webhook drops
to free. Real SQL against the bench Postgres; skipped without it. Touches three users and
restores them."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.workers.subscription_tasks import _expire_lapsed_paid_subscriptions

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")
SET = text("""UPDATE users SET subscription_tier = CAST(:tier AS subscriptiontier),
    subscription_status = CAST(:status AS subscriptionstatus), subscription_expires_at = :exp WHERE id = :id""")


def test_only_long_lapsed_paid_subs_are_dropped():
    async def go():
        engine = create_async_engine(DB_URL)
        try:
            async with engine.connect() as c:
                rows = (await c.execute(text(
                    "SELECT id, subscription_tier::text, subscription_status::text, subscription_expires_at "
                    "FROM users ORDER BY id LIMIT 3"))).all()
        except Exception:
            await engine.dispose()
            pytest.skip("bench Postgres not reachable")
        now = datetime.now(timezone.utc)
        (lapsed, *_), (recent, *_), (comped, *_) = rows
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as c:
                await c.execute(SET, {"id": lapsed, "tier": "PRO", "status": "ACTIVE", "exp": now - timedelta(days=5)})
                await c.execute(SET, {"id": recent, "tier": "PRO", "status": "ACTIVE", "exp": now - timedelta(days=1)})
                await c.execute(SET, {"id": comped, "tier": "PRO", "status": "COMPED", "exp": now - timedelta(days=9)})
            async with factory() as db:
                dropped = await _expire_lapsed_paid_subscriptions(now, db)
            assert lapsed in dropped and recent not in dropped and comped not in dropped
            async with engine.connect() as c:
                tiers = dict((await c.execute(text(
                    "SELECT id, subscription_tier::text FROM users WHERE id IN (:a, :b, :c)"),
                    {"a": lapsed, "b": recent, "c": comped})).all())
            assert tiers == {lapsed: "FREE", recent: "PRO", comped: "PRO"}
        finally:
            async with engine.begin() as c:
                for uid, tier, status, exp in rows:
                    await c.execute(SET, {"id": uid, "tier": tier, "status": status, "exp": exp})
            await engine.dispose()
    asyncio.run(go())
