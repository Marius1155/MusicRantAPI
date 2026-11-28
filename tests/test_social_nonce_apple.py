"""D11: Google/Apple tokens are bound to a one-time nonce; Apple refresh tokens are kept
(encrypted) and revoked with Apple when the account is deleted."""
import asyncio
import os
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from redis.asyncio import Redis

import app.core.redis as core_redis
import app.integrations.apple_signin as apple
from app.core.config import settings
from app.integrations.social_auth import SocialAuthError, SocialIdentity, check_nonce, nonce_hash

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")


def _identity(nonce=None):
    return SocialIdentity(provider="google", sub="s", email=None, email_verified=False, name=None, nonce=nonce)


def test_nonce_must_match_and_works_once(monkeypatch):
    async def go():
        r = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            await r.ping()
        except Exception:
            pytest.skip("no Redis")
        core_redis.redis = r
        await r.flushdb()
        try:
            await check_nonce(_identity(nonce_hash("raw-1")), "raw-1")
            with pytest.raises(SocialAuthError, match="already used"):
                await check_nonce(_identity(nonce_hash("raw-1")), "raw-1")
            with pytest.raises(SocialAuthError, match="doesn't match"):
                await check_nonce(_identity(nonce_hash("raw-2")), "something-else")
            with pytest.raises(SocialAuthError, match="doesn't match"):
                await check_nonce(_identity(nonce_hash("raw-3")), None)  # token has one, request not
            await check_nonce(_identity(None), None)  # old app build, allowed for now
            monkeypatch.setattr(settings, "SOCIAL_NONCE_REQUIRED", True)
            with pytest.raises(SocialAuthError, match="update the app"):
                await check_nonce(_identity(None), None)
        finally:
            await r.flushdb()
            await r.aclose()
    asyncio.run(go())


@pytest.fixture
def apple_key(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    monkeypatch.setattr(settings, "APPLE_SIGNIN_KEY_ID", "KEY123")
    monkeypatch.setattr(settings, "APPLE_SIGNIN_PRIVATE_KEY", pem)
    monkeypatch.setattr(settings, "APPLE_TEAM_ID", "TEAM123")
    return key.public_key()


def test_client_secret_is_what_apple_expects(apple_key):
    secret = apple._client_secret("app.musicrant.ios")
    assert jwt.get_unverified_header(secret)["kid"] == "KEY123"
    claims = jwt.decode(secret, apple_key, algorithms=["ES256"], audience="https://appleid.apple.com")
    assert claims["iss"] == "TEAM123" and claims["sub"] == "app.musicrant.ios"
    assert claims["exp"] - claims["iat"] <= 300


def test_seal_round_trip_and_garbage():
    sealed = apple.seal("app.musicrant.ios", "r.token")
    assert "r.token" not in sealed
    assert apple.unseal(sealed) == ("app.musicrant.ios", "r.token")
    assert apple.unseal("garbage") is None


def _fake_apple(monkeypatch, status=200, body=None):
    seen = []

    def handler(request: httpx.Request):
        seen.append((str(request.url), {k: v[0] for k, v in parse_qs(request.content.decode()).items()}))
        return httpx.Response(status, json=body or {})

    real = httpx.AsyncClient
    monkeypatch.setattr(apple.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


def test_exchange_then_revoke(apple_key, monkeypatch):
    seen = _fake_apple(monkeypatch, body={"refresh_token": "r.abc"})
    token = asyncio.run(apple.exchange_code("app.musicrant.ios", "code-1"))
    assert token == "r.abc"
    url, form = seen[-1]
    assert url == apple._TOKEN_URL and form["code"] == "code-1" and form["grant_type"] == "authorization_code"
    assert asyncio.run(apple.revoke(apple.seal("app.musicrant.ios", token))) is True
    url, form = seen[-1]
    assert url == apple._REVOKE_URL and form["token"] == "r.abc" and form["token_type_hint"] == "refresh_token"
    assert form["client_id"] == "app.musicrant.ios"


def test_apple_refusal_and_unconfigured_are_soft(apple_key, monkeypatch):
    _fake_apple(monkeypatch, status=400, body={"error": "invalid_grant"})
    assert asyncio.run(apple.exchange_code("app.musicrant.ios", "bad")) is None
    monkeypatch.setattr(settings, "APPLE_SIGNIN_KEY_ID", "")
    assert asyncio.run(apple.exchange_code("app.musicrant.ios", "x")) is None
    assert asyncio.run(apple.revoke(apple.seal("a", "b"))) is False


def test_sign_in_keeps_the_refresh_token(monkeypatch):
    import app.api.auth as auth
    user = SimpleNamespace(apple_refresh_token=None)

    class Db:
        async def scalar(self, q):
            return user

        async def commit(self):
            pass

    async def exchange(client_id, code):
        return f"refresh-for-{code}"

    monkeypatch.setattr(auth.apple_signin, "exchange_code", exchange)
    identity = SocialIdentity(provider="apple", sub="a1", email=None, email_verified=False, name=None,
                              audience="app.musicrant.ios")
    asyncio.run(auth._keep_apple_refresh_token(Db(), identity, "c9"))
    assert apple.unseal(user.apple_refresh_token) == ("app.musicrant.ios", "refresh-for-c9")
