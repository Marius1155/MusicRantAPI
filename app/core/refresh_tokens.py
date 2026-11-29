"""Refresh-token store: one Postgres row per token (refresh_tokens).

Kept in Postgres, not Valkey, so losing the cache cannot sign everyone out. Each call uses
its own short session and commits at once: a claim has to be visible to a concurrent
refresh straight away, and must not ride on (or commit) the caller's transaction.

Only the 30-second grace entry, which holds the pair just issued so a retry gets it back,
stays in Valkey: losing it costs at most one failed retry, and it keeps live tokens out of
the database.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.core import redis as cache
from app.core.database import async_session_factory
from app.core.security import REFRESH_TOKEN_EXPIRE_DAYS

logger = logging.getLogger(__name__)

_sessions = async_session_factory

REFRESH_GRACE_SEC = 30
REFRESH_PENDING = "pending"


def _grace_key(jti: str) -> str:
    return f"refresh_grace:{jti}"


async def store_refresh_token(jti: str, user_id: int, family: str | None = None) -> None:
    expires = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    async with _sessions() as db:
        await db.execute(
            text("INSERT INTO refresh_tokens (jti, user_id, family, expires_at) "
                 "VALUES (:jti, :user_id, :family, :expires)"),
            {"jti": jti, "user_id": user_id, "family": family or jti, "expires": expires},
        )
        await db.commit()


# One claim per refresh attempt (D2). Outcomes:
#   claimed  - this request used the token; it must mint the next pair and publish it
#   pending  - another request claimed it a moment ago and is still minting
#   {json}   - claimed within the grace window: the pair already issued for it
#   reused   - an older token of a family whose current token is still live: two parties
#              hold copies of this session
#   invalid  - unknown, logged out, revoked or expired
# "reused" requires the family to still have a live token, so a token replayed after a
# logout, device removal or sign-out-everywhere is just invalid, not an alarm.
_CLAIM = text("""
UPDATE refresh_tokens SET claimed_at = now()
WHERE jti = :jti AND user_id = :user_id AND claimed_at IS NULL AND expires_at > now()
RETURNING jti
""")

_IN_GRACE = text("""
SELECT claimed_at > now() - make_interval(secs => :grace)
FROM refresh_tokens WHERE jti = :jti AND user_id = :user_id
""")

_FAMILY_LIVE = text("""
SELECT 1 FROM refresh_tokens
WHERE family = :family AND user_id = :user_id AND jti <> :jti
  AND claimed_at IS NULL AND expires_at > now()
LIMIT 1
""")


async def claim_refresh_token(jti: str, user_id: int, family: str) -> str:
    args = {"jti": jti, "user_id": user_id}
    async with _sessions() as db:
        # The row lock makes this the single winner when two requests race.
        if await db.scalar(_CLAIM, args):
            await db.commit()
            await publish_refresh_result(jti, REFRESH_PENDING)
            return "claimed"
        if await db.scalar(_IN_GRACE, {**args, "grace": REFRESH_GRACE_SEC}):
            # The winner may not have published yet; treat a missing entry as still minting.
            return await read_refresh_result(jti) or REFRESH_PENDING
        if await db.scalar(_FAMILY_LIVE, {**args, "family": family}):
            return "reused"
    return "invalid"


async def publish_refresh_result(jti: str, result_json: str) -> None:
    """What a retry of the same token within the grace window gets back: the same pair."""
    try:
        await cache.redis.set(_grace_key(jti), result_json, ex=REFRESH_GRACE_SEC)
    except Exception:
        logger.warning("refresh grace entry not written for %s", jti, exc_info=True)


async def read_refresh_result(jti: str) -> str | None:
    try:
        return await cache.redis.get(_grace_key(jti))
    except Exception:
        return REFRESH_PENDING  # unknown, not invalid: a 401 would sign the phone out


async def release_refresh_claim(jti: str, user_id: int, family: str) -> None:
    """Undo a claim whose minting failed, so the phone's retry works instead of being
    treated as a replay. Drops the half-minted successor if it was already stored."""
    async with _sessions() as db:
        await db.execute(
            text("DELETE FROM refresh_tokens WHERE family = :family AND user_id = :user_id "
                 "AND jti <> :jti AND claimed_at IS NULL"),
            {"jti": jti, "user_id": user_id, "family": family},
        )
        await db.execute(
            text("UPDATE refresh_tokens SET claimed_at = NULL WHERE jti = :jti AND user_id = :user_id"),
            {"jti": jti, "user_id": user_id},
        )
        await db.commit()
    try:
        await cache.redis.delete(_grace_key(jti))
    except Exception:
        logger.warning("refresh grace entry not cleared for %s", jti, exc_info=True)


async def revoke_refresh_family(family: str, user_id: int) -> str | None:
    """End a rotation chain. Returns its live token's jti (for the device row) or None if
    the chain had already ended."""
    async with _sessions() as db:
        rows = (await db.execute(
            text("DELETE FROM refresh_tokens WHERE family = :family AND user_id = :user_id "
                 "RETURNING jti, claimed_at IS NULL AND expires_at > now() AS live"),
            {"family": family, "user_id": user_id},
        )).all()
        await db.commit()
    return next((jti for jti, live in rows if live), None)


async def revoke_refresh_token(jti: str, user_id: int | None = None) -> str | None:
    """Drop one refresh token and return its sign-in family (None if it was no longer live)."""
    sql = "DELETE FROM refresh_tokens WHERE jti = :jti"
    if user_id is not None:
        sql += " AND user_id = :user_id"
    async with _sessions() as db:
        row = (await db.execute(
            text(sql + " RETURNING family, claimed_at IS NULL AND expires_at > now() AS live"),
            {"jti": jti, "user_id": user_id},
        )).first()
        await db.commit()
    return row.family if row is not None and row.live else None


async def revoke_all_refresh_tokens(user_id: int) -> None:
    """Invalidate every refresh token for a user (forces re-login everywhere)."""
    async with _sessions() as db:
        await db.execute(text("DELETE FROM refresh_tokens WHERE user_id = :user_id"), {"user_id": user_id})
        await db.commit()


async def prune_refresh_tokens() -> int:
    """Delete expired tokens and claimed ones past their grace window. Returns the count."""
    async with _sessions() as db:
        result = await db.execute(text(
            "DELETE FROM refresh_tokens WHERE expires_at < now() "
            "OR claimed_at < now() - make_interval(secs => :grace)"
        ), {"grace": REFRESH_GRACE_SEC})
        await db.commit()
    return result.rowcount or 0
