"""D4: past 5 failures an account needs a captcha per attempt; 20 from one IP lock that IP.

Runs against a real Redis (`docker compose -f bench/docker-compose.yml up -d redis`, port
6399), skipped when none is reachable.
"""
import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis

import app.api.auth as auth
import app.core.ratelimit as rl
from app.core.config import settings
from app.integrations.hcaptcha import CaptchaError
from app.schemas.auth import LoginRequest

URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")
GOOD = "right-password"


class _Result:
    def __init__(self, user):
        self.user = user

    def scalar_one_or_none(self):
        return self.user


class _Db:
    def __init__(self, user):
        self.user = user

    async def execute(self, query):
        return _Result(self.user)

    async def commit(self):
        pass


@pytest.fixture
def env(monkeypatch):
    async def reachable():
        probe = Redis.from_url(URL, decode_responses=True)
        try:
            return await probe.ping()
        except Exception:
            return False
        finally:
            await probe.aclose()
    if not asyncio.run(reachable()):
        pytest.skip("no Redis for the login tests")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    solved = {"ok"}  # captcha tokens hCaptcha would accept

    async def verify_captcha(token, ip=None):
        if token not in solved:
            raise CaptchaError("Captcha required." if token is None else "Captcha verification failed.")

    async def verify_password_async(plain, hashed):
        return plain == GOOD

    async def issue(user_id, db, device=None, is_new_user=False):
        return "tokens"

    monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
    monkeypatch.setattr(auth, "captcha_enabled", lambda: True)
    monkeypatch.setattr(auth, "verify_password_async", verify_password_async)
    monkeypatch.setattr(auth, "_issue_tokens", issue)
    monkeypatch.setattr(auth, "client_ip", lambda request: request.ip)
    return monkeypatch


def run(coro):
    async def wrapped():
        rl.redis = Redis.from_url(URL, decode_responses=True)
        await rl.redis.flushdb()
        try:
            return await coro
        finally:
            await rl.redis.flushdb()
            await rl.redis.aclose()
    return asyncio.run(wrapped())


USER = SimpleNamespace(id=1, hashed_password="$argon2id$v=19$m=19456,t=2,p=1$c2FsdHNhbHQ$aGFzaA", is_active=True, is_verified=True)


async def attempt(password, ip="1.1.1.1", captcha=None, who="marius"):
    req = SimpleNamespace(ip=ip)
    data = LoginRequest(identifier=who, password=password, captcha_token=captcha)
    try:
        return await auth.login(req, data, db=_Db(USER))
    except HTTPException as e:
        return e.status_code


def test_captcha_after_five_failures_from_anywhere(env):
    async def go():
        for i in range(5):
            assert await attempt("wrong", ip=f"10.0.0.{i}") == 401
        # the real owner on a fresh IP: asked for a captcha, not locked out
        assert await attempt(GOOD, ip="9.9.9.9") == 428
        assert await attempt(GOOD, ip="9.9.9.9", captcha="ok") == "tokens"
        # success cleared the account counter
        assert await attempt(GOOD, ip="9.9.9.9") == "tokens"
    run(go())


def test_bad_captcha_is_not_a_password_failure(env):
    async def go():
        for _ in range(5):
            await attempt("wrong")
        for _ in range(30):
            assert await attempt("wrong", captcha="forged") == 428
        # 30 rejected captchas later, the IP is still not locked
        assert await attempt(GOOD, captcha="ok") == "tokens"
    run(go())


def test_twenty_failures_lock_that_ip_only(env):
    async def go():
        for _ in range(5):
            await attempt("wrong", ip="6.6.6.6")
        for _ in range(15):
            assert await attempt("wrong", ip="6.6.6.6", captcha="ok") == 401
        assert await attempt(GOOD, ip="6.6.6.6", captcha="ok") == 429
        assert await attempt(GOOD, ip="7.7.7.7", captcha="ok") == "tokens"
    run(go())


def test_other_accounts_are_unaffected(env):
    async def go():
        for _ in range(5):
            await attempt("wrong", who="victim")
        assert await attempt(GOOD, who="someone-else") == "tokens"
    run(go())


def test_without_a_captcha_configured_it_falls_back_to_the_lock(env):
    env.setattr(auth, "captcha_enabled", lambda: False)

    async def go():
        for _ in range(5):
            await attempt("wrong")
        assert await attempt(GOOD) == 429
    run(go())
