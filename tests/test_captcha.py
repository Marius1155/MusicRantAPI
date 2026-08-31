"""Signup captcha (audit "problem 9").

A signup flood rotates both the email and the IP, so no rate limit can key on anything and
each request mails a code to a stranger. The captcha is the only control that keys on
something the attacker can't cycle cheaply. These pin the behaviours that decide whether it
protects anything, and whether an hCaptcha outage takes signup down with it.
"""
import asyncio

import httpx
import pytest

from app.core.config import settings
from app.integrations import hcaptcha
from app.integrations.hcaptcha import CaptchaError, captcha_enabled, verify_captcha


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload, self.status_code = payload, status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)

    def json(self):
        return self._payload


def _client(result):
    class _C:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **kw):
            if isinstance(result, Exception):
                raise result
            return result

    return lambda *a, **kw: _C()


def _verify(token, result, monkeypatch, secret="s3cret"):
    monkeypatch.setattr(settings, "HCAPTCHA_SECRET", secret)
    monkeypatch.setattr(hcaptcha.httpx, "AsyncClient", _client(result))
    return asyncio.run(verify_captcha(token, "1.2.3.4"))


def test_disabled_when_no_secret_is_configured(monkeypatch):
    """Dev and tests must not need network or an hCaptcha account."""
    monkeypatch.setattr(settings, "HCAPTCHA_SECRET", "")
    assert captcha_enabled() is False
    asyncio.run(verify_captcha(None))  # must not raise


def test_missing_token_is_rejected_when_enabled(monkeypatch):
    monkeypatch.setattr(settings, "HCAPTCHA_SECRET", "s3cret")
    with pytest.raises(CaptchaError):
        asyncio.run(verify_captcha(None))


def test_a_good_solve_passes(monkeypatch):
    _verify("tok", _Resp({"success": True}), monkeypatch)


def test_a_rejected_solve_raises(monkeypatch):
    with pytest.raises(CaptchaError):
        _verify("tok", _Resp({"success": False, "error-codes": ["invalid-input-response"]}), monkeypatch)


def test_a_replayed_token_is_rejected(monkeypatch):
    """Reusing one solve for a flood is the obvious bypass."""
    with pytest.raises(CaptchaError) as exc:
        _verify("tok", _Resp({"success": False,
                              "error-codes": ["invalid-or-already-seen-response"]}), monkeypatch)
    assert "again" in str(exc.value).lower()   # client should silently re-challenge


def test_an_hcaptcha_outage_does_not_block_signup(monkeypatch):
    """Fail open on *their* outage: rate limits and per-address email caps still apply, and
    taking signup down for everyone is a worse outcome than the attack."""
    _verify("tok", httpx.RequestError("connection refused"), monkeypatch)


def test_a_malformed_response_does_not_block_signup(monkeypatch):
    class _Bad(_Resp):
        def json(self):
            raise ValueError("not json")

    _verify("tok", _Bad({}), monkeypatch)


def test_an_http_error_does_not_block_signup(monkeypatch):
    _verify("tok", _Resp({}, status_code=502), monkeypatch)


def test_the_signup_handler_can_actually_reach_the_verifier():
    """These helpers shipped used-but-unimported once and signup 500'd on every attempt.

    The unit tests above call verify_captcha directly, so they stayed green while the
    endpoint raised NameError; this pins the binding the handler itself resolves.
    """
    from app.api import auth

    assert auth.verify_captcha is verify_captcha
    assert auth.CaptchaError is CaptchaError
