"""Signup email guards: disposable domains and the Resend (Svix) webhook signature."""
import base64
import hashlib
import hmac
import time

import pytest

from app.api.auth import _addresses_to_suppress, _is_disposable, _resend_signature_ok
from app.core.config import settings

_KEY = b"a-test-signing-key-of-decent-length"
_SECRET = "whsec_" + base64.b64encode(_KEY).decode()


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setattr(settings, "RESEND_WEBHOOK_SECRET", _SECRET)


def _sign(msg_id: str, ts: str, body: bytes, key: bytes = _KEY) -> str:
    signed = b".".join([msg_id.encode(), ts.encode(), body])
    return "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


# disposable domains

def test_known_throwaway_domains_are_rejected():
    for addr in ("x@mailinator.com", "X@Guerrillamail.com ", "a@10minutemail.com"):
        assert _is_disposable(addr)


def test_real_domains_pass():
    for addr in ("marius@gmail.com", "a@musicrant.app", "b@protonmail.com"):
        assert not _is_disposable(addr)


def test_lookalike_domain_is_not_matched():
    # substring matching would wrongly catch this; we match the full domain only
    assert not _is_disposable("a@notmailinator.company")


# Resend webhook signature

def test_valid_signature_accepted(secret):
    body, ts, mid = b'{"type":"email.bounced"}', str(int(time.time())), "msg_1"
    assert _resend_signature_ok(mid, ts, body, _sign(mid, ts, body))


def test_tampered_body_rejected(secret):
    body, ts, mid = b'{"type":"email.bounced"}', str(int(time.time())), "msg_1"
    header = _sign(mid, ts, body)
    assert not _resend_signature_ok(mid, ts, b'{"type":"email.delivered"}', header)


def test_wrong_key_rejected(secret):
    body, ts, mid = b"{}", str(int(time.time())), "msg_1"
    assert not _resend_signature_ok(mid, ts, body, _sign(mid, ts, body, key=b"attacker-key"))


def test_replayed_old_delivery_rejected(secret):
    # Signature is genuine; only the age disqualifies it.
    body, mid = b"{}", "msg_1"
    ts = str(int(time.time()) - 3600)
    assert not _resend_signature_ok(mid, ts, body, _sign(mid, ts, body))


def test_mismatched_message_id_rejected(secret):
    body, ts = b"{}", str(int(time.time()))
    assert not _resend_signature_ok("msg_2", ts, body, _sign("msg_1", ts, body))


def test_rotation_accepts_any_listed_signature(secret):
    body, ts, mid = b"{}", str(int(time.time())), "msg_1"
    header = _sign(mid, ts, body, key=b"old-key") + " " + _sign(mid, ts, body)
    assert _resend_signature_ok(mid, ts, body, header)


def test_missing_or_malformed_headers_rejected(secret):
    body, ts, mid = b"{}", str(int(time.time())), "msg_1"
    good = _sign(mid, ts, body)
    assert not _resend_signature_ok("", ts, body, good)
    assert not _resend_signature_ok(mid, "", body, good)
    assert not _resend_signature_ok(mid, "not-a-number", body, good)
    assert not _resend_signature_ok(mid, ts, body, "")
    assert not _resend_signature_ok(mid, ts, body, "garbage")
    assert not _resend_signature_ok(mid, ts, body, good.replace("v1,", "v0,"))


def test_unconfigured_secret_rejects_everything(monkeypatch):
    monkeypatch.setattr(settings, "RESEND_WEBHOOK_SECRET", "")
    body, ts, mid = b"{}", str(int(time.time())), "msg_1"
    assert not _resend_signature_ok(mid, ts, body, _sign(mid, ts, body))


# which delivery events actually suppress an address

def _event(kind: str, to=("a@b.com",), bounce_type=None):
    data = {"to": list(to)}
    if bounce_type is not None:
        data["bounce"] = {"type": bounce_type, "subType": "General"}
    return {"type": kind, "data": data}


def test_permanent_bounce_suppresses():
    addrs, reason = _addresses_to_suppress(_event("email.bounced", bounce_type="Permanent"))
    assert addrs == ["a@b.com"] and reason == "hard bounce"


def test_spam_complaint_suppresses():
    addrs, reason = _addresses_to_suppress(_event("email.complained"))
    assert addrs == ["a@b.com"] and reason == "spam complaint"


def test_transient_bounce_does_not_suppress():
    # A full mailbox must not cost a real user weeks of undeliverable codes.
    assert _addresses_to_suppress(_event("email.bounced", bounce_type="Transient")) == ([], "")


def test_bounce_with_unknown_or_missing_type_does_not_suppress():
    assert _addresses_to_suppress(_event("email.bounced", bounce_type="Undetermined")) == ([], "")
    assert _addresses_to_suppress(_event("email.bounced")) == ([], "")


def test_ordinary_delivery_events_suppress_nothing():
    for kind in ("email.sent", "email.delivered", "email.delivery_delayed", "email.opened"):
        assert _addresses_to_suppress(_event(kind)) == ([], "")


def test_multiple_recipients_all_suppressed():
    addrs, _ = _addresses_to_suppress(
        _event("email.complained", to=("a@b.com", "c@d.com"))
    )
    assert addrs == ["a@b.com", "c@d.com"]


def test_malformed_payloads_are_survivable():
    for payload in ({}, {"type": "email.bounced"}, {"type": "email.complained", "data": None}):
        assert _addresses_to_suppress(payload) == ([], "")
