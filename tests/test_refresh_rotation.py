"""D2: single-use refresh tokens, a 30s grace replay, and family revocation on reuse.

Tokens live in Postgres and the grace entry in Redis, so this needs the bench stack
(`docker compose -f bench/docker-compose.yml up -d`, migrated to head; Redis on 6399) and
is skipped without it. Rows it creates belong to one existing user and are removed after.
"""
import asyncio
import os

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.auth as auth
import app.core.redis as cache
import app.core.refresh_tokens as rt
from app.core.security import create_refresh_token, decode_token
from app.schemas.auth import RefreshRequest

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")
DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
)


@pytest.fixture
def live(monkeypatch):
    removed: list[str] = []

    async def rotate_device(db, old, new, device=None):
        return None

    async def remove_device_by_jti(db, jti):
        removed.append(jti)

    async def end_session(db, user_id, family):
        removed.append(f"session:{family}")

    async def email(to, title, detail):
        removed.append(f"email:{to}")

    monkeypatch.setattr(auth, "rotate_device", rotate_device)
    monkeypatch.setattr(auth, "remove_device_by_jti", remove_device_by_jti)
    monkeypatch.setattr(auth, "end_session", end_session)
    monkeypatch.setattr(auth, "_safe_security_email", email)
    monkeypatch.setattr(cache, "redis", None)
    monkeypatch.setattr(rt, "_sessions", None)
    return removed


def run(body):
    """Run body(user_id) against the bench Postgres + Redis, bound to this loop."""
    async def wrapped():
        engine = create_async_engine(DB_URL)
        cache.redis = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            async with engine.connect() as c:
                uid = (await c.execute(text("SELECT id FROM users ORDER BY id LIMIT 1"))).scalar()
            await cache.redis.ping()
        except Exception:
            await engine.dispose()
            await cache.redis.aclose()
            pytest.skip("bench Postgres/Redis not reachable")
        rt._sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await cache.redis.flushdb()
            return await body(uid)
        finally:
            async with engine.begin() as c:
                await c.execute(text("DELETE FROM refresh_tokens WHERE user_id = :u"), {"u": uid})
            await cache.redis.flushdb()
            await cache.redis.aclose()
            await engine.dispose()
    return asyncio.run(wrapped())


async def sign_in(user_id):
    token, jti = create_refresh_token(user_id)
    await rt.store_refresh_token(jti, user_id)
    return token


class _Db:
    async def get(self, model, pk):
        from types import SimpleNamespace
        return SimpleNamespace(id=pk, email=f"user{pk}@example.invalid")


async def refresh(token):
    return await auth.refresh(RefreshRequest(refresh_token=token), db=_Db())


async def _end_grace(token):
    """Pretend the 30s grace window has passed for this token."""
    jti = decode_token(token)["jti"]
    await cache.redis.delete(rt._grace_key(jti))
    async with rt._sessions() as db:
        await db.execute(text(
            "UPDATE refresh_tokens SET claimed_at = now() - interval '1 minute' WHERE jti = :j"
        ), {"j": jti})
        await db.commit()


def test_rotation_keeps_the_family(live):
    async def go(uid):
        t0 = await sign_in(uid)
        t1 = (await refresh(t0)).refresh_token
        assert decode_token(t1)["fam"] == decode_token(t0)["jti"]
        t2 = (await refresh(t1)).refresh_token
        assert decode_token(t2)["fam"] == decode_token(t0)["jti"]
    run(go)


def test_concurrent_refreshes_share_one_pair(live):
    async def go(uid):
        t0 = await sign_in(uid)
        a, b = await asyncio.gather(refresh(t0), refresh(t0))
        assert a.refresh_token == b.refresh_token and a.access_token == b.access_token
    run(go)


def test_retry_within_grace_gets_the_same_pair(live):
    async def go(uid):
        t0 = await sign_in(uid)
        first = await refresh(t0)
        again = await refresh(t0)
        assert again.refresh_token == first.refresh_token
        assert live == []
    run(go)


def test_reuse_after_grace_signs_the_family_out(live):
    async def go(uid):
        t0 = await sign_in(uid)
        t1 = (await refresh(t0)).refresh_token
        await _end_grace(t0)
        with pytest.raises(HTTPException) as e:
            await refresh(t0)
        assert e.value.status_code == 401
        # the live session's device row goes, and its access tokens stop working (D3)
        assert live == [
            decode_token(t1)["jti"], f"session:{decode_token(t0)['jti']}",
            f"email:user{uid}@example.invalid",
        ]
        with pytest.raises(HTTPException):
            await refresh(t1)  # the thief's (or the owner's) current token is dead
    run(go)


def test_old_token_after_logout_is_not_an_alarm(live):
    async def go(uid):
        t0 = await sign_in(uid)
        t1 = (await refresh(t0)).refresh_token
        assert await rt.revoke_refresh_token(decode_token(t1)["jti"], uid) == decode_token(t0)["jti"]
        await _end_grace(t0)
        with pytest.raises(HTTPException) as e:
            await refresh(t0)
        assert e.value.status_code == 401 and live == []
    run(go)


def test_failed_mint_releases_the_claim(live, monkeypatch):
    async def go(uid):
        t0 = await sign_in(uid)

        async def boom(*a, **k):
            raise RuntimeError("db down")
        monkeypatch.setattr(auth, "rotate_device", boom)
        with pytest.raises(RuntimeError):
            await refresh(t0)

        async def ok(*a, **k):
            return None
        monkeypatch.setattr(auth, "rotate_device", ok)
        t1 = (await refresh(t0)).refresh_token  # the phone's retry still works
        async with rt._sessions() as db:
            live_rows = (await db.execute(text(
                "SELECT jti FROM refresh_tokens WHERE family = :f AND claimed_at IS NULL"
            ), {"f": decode_token(t0)["jti"]})).scalars().all()
        assert live_rows == [decode_token(t1)["jti"]]  # the half-minted token is gone
    run(go)


def test_sign_out_everywhere_kills_every_token(live):
    async def go(uid):
        a, b = await sign_in(uid), await sign_in(uid)
        await rt.revoke_all_refresh_tokens(uid)
        for token in (a, b):
            with pytest.raises(HTTPException):
                await refresh(token)
    run(go)


def test_tokens_survive_losing_redis(live):
    async def go(uid):
        t0 = await sign_in(uid)
        await cache.redis.flushdb()  # the cache is wiped; the session is not
        assert (await refresh(t0)).refresh_token
    run(go)


def test_prune_keeps_live_tokens(live):
    async def go(uid):
        t0 = await sign_in(uid)
        t1 = (await refresh(t0)).refresh_token
        await _end_grace(t0)
        assert await rt.prune_refresh_tokens() >= 1
        async with rt._sessions() as db:
            left = (await db.execute(text(
                "SELECT jti FROM refresh_tokens WHERE user_id = :u"
            ), {"u": uid})).scalars().all()
        assert left == [decode_token(t1)["jti"]]
    run(go)
