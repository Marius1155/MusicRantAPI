"""D2: single-use refresh tokens, a 30s grace replay, and family revocation on reuse.

Runs against a real Redis (the Lua is the point), skipped when none is reachable:
`docker compose -f bench/docker-compose.yml up -d redis` serves one on 6399.
"""
import asyncio
import os

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis

import app.api.auth as auth
import app.core.redis as r
from app.core.security import create_refresh_token, decode_token
from app.schemas.auth import RefreshRequest

URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")


@pytest.fixture
def live(monkeypatch):
    async def reachable():
        probe = Redis.from_url(URL, decode_responses=True)
        try:
            return await probe.ping()
        except Exception:
            return False
        finally:
            await probe.aclose()
    if not asyncio.run(reachable()):
        pytest.skip("no Redis for the rotation tests")
    monkeypatch.setattr(r, "redis", None)
    removed: list[str] = []

    async def rotate_device(db, old, new, device=None):
        return None

    async def remove_device_by_jti(db, jti):
        removed.append(jti)

    monkeypatch.setattr(auth, "rotate_device", rotate_device)
    async def end_session(db, user_id, family):
        removed.append(f"session:{family}")

    async def email(to, title, detail):
        removed.append(f"email:{to}")

    monkeypatch.setattr(auth, "_safe_security_email", email)

    monkeypatch.setattr(auth, "remove_device_by_jti", remove_device_by_jti)
    monkeypatch.setattr(auth, "end_session", end_session)
    return removed


def run(coro):
    async def wrapped():
        r.redis = Redis.from_url(URL, decode_responses=True)  # bound to this loop
        await r.redis.flushdb()
        try:
            return await coro
        finally:
            await r.redis.flushdb()
            await r.redis.aclose()
    return asyncio.run(wrapped())


async def sign_in(user_id=7):
    token, jti = create_refresh_token(user_id)
    await r.store_refresh_token(jti, user_id)
    return token


class _Db:
    async def get(self, model, pk):
        from types import SimpleNamespace
        return SimpleNamespace(id=pk, email=f"user{pk}@example.invalid")


async def refresh(token):
    return await auth.refresh(RefreshRequest(refresh_token=token), db=_Db())


def test_rotation_keeps_the_family(live):
    async def go():
        t0 = await sign_in()
        t1 = (await refresh(t0)).refresh_token
        assert decode_token(t1)["fam"] == decode_token(t0)["jti"]
        t2 = (await refresh(t1)).refresh_token
        assert decode_token(t2)["fam"] == decode_token(t0)["jti"]
    run(go())


def test_concurrent_refreshes_share_one_pair(live):
    async def go():
        t0 = await sign_in()
        a, b = await asyncio.gather(refresh(t0), refresh(t0))
        assert a.refresh_token == b.refresh_token and a.access_token == b.access_token
    run(go())


def test_retry_within_grace_gets_the_same_pair(live):
    async def go():
        t0 = await sign_in()
        first = await refresh(t0)
        again = await refresh(t0)
        assert again.refresh_token == first.refresh_token
        assert live == []
    run(go())


def test_reuse_after_grace_signs_the_family_out(live):
    async def go():
        t0 = await sign_in()
        t1 = (await refresh(t0)).refresh_token
        await r.redis.delete(r._grace_key(decode_token(t0)["jti"]))  # 30s have passed
        with pytest.raises(HTTPException) as e:
            await refresh(t0)
        assert e.value.status_code == 401
        # the live session's device row goes, and its access tokens stop working (D3)
        assert live == [decode_token(t1)["jti"], f"session:{decode_token(t0)['jti']}", "email:user7@example.invalid"]
        with pytest.raises(HTTPException):
            await refresh(t1)  # the thief's (or the owner's) current token is dead
    run(go())


def test_old_token_after_logout_is_not_an_alarm(live):
    async def go():
        t0 = await sign_in()
        t1 = (await refresh(t0)).refresh_token
        await r.revoke_refresh_token(decode_token(t1)["jti"], 7)  # logged out
        await r.redis.delete(r._grace_key(decode_token(t0)["jti"]))
        with pytest.raises(HTTPException) as e:
            await refresh(t0)
        assert e.value.status_code == 401 and live == []
    run(go())


def test_failed_mint_releases_the_claim(live, monkeypatch):
    async def go():
        t0 = await sign_in()

        async def boom(*a, **k):
            raise RuntimeError("db down")
        monkeypatch.setattr(auth, "rotate_device", boom)
        with pytest.raises(RuntimeError):
            await refresh(t0)

        async def ok(*a, **k):
            return None
        monkeypatch.setattr(auth, "rotate_device", ok)
        assert (await refresh(t0)).refresh_token  # the phone's retry still works
    run(go())


def test_pre_family_tokens_start_their_own_family(live):
    async def go():
        import jwt as pyjwt
        from datetime import datetime, timedelta, timezone
        from app.core.config import settings
        legacy = pyjwt.encode(
            {"sub": "7", "type": "refresh", "jti": "legacy-1",
             "exp": datetime.now(timezone.utc) + timedelta(days=1)},
            settings.SECRET_KEY, algorithm="HS256",
        )
        await r.redis.set("refresh:legacy-1", 7)
        t1 = (await refresh(legacy)).refresh_token
        assert decode_token(t1)["fam"] == "legacy-1"
    run(go())
