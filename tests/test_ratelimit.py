"""Limiter identity: who a request is attributed to for rate-limiting purposes."""
import jwt
from starlette.requests import Request

from app.core.ratelimit import client_ip, client_key
from app.core.security import create_access_token, create_refresh_token

ALB = "172.31.5.10"    # VPC-private: what the ALB looks like to a task
DIRECT = "9.9.9.9"     # public peer: someone talking to the app without a trusted proxy


def _request(headers: dict[str, str] | None = None, peer: str | None = ALB) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    if peer is not None:
        scope["client"] = (peer, 1234)
    return Request(scope)


# trusting proxy headers, but only from a proxy

def test_trusted_peer_headers_are_believed():
    assert client_ip(_request({"CF-Connecting-IP": "203.0.113.7"})) == "203.0.113.7"


def test_trusted_peer_with_no_headers_falls_back_to_peer():
    assert client_ip(_request({})) == ALB


def test_forged_cf_header_from_an_untrusted_peer_is_ignored():
    # The fix: previously returned the attacker-chosen 1.1.1.1.
    req = _request({"CF-Connecting-IP": "1.1.1.1"}, peer=DIRECT)
    assert client_ip(req) == DIRECT


def test_forged_xff_from_an_untrusted_peer_is_ignored():
    req = _request({"X-Forwarded-For": "1.1.1.1"}, peer=DIRECT)
    assert client_ip(req) == DIRECT


def test_unknown_peer_when_there_is_no_client():
    assert client_ip(_request({"CF-Connecting-IP": "1.1.1.1"}, peer=None)) == "unknown"


# X-Forwarded-For is read from the right

def test_xff_takes_the_rightmost_entry():
    # Left end is caller-supplied; our infrastructure appends on the right.
    req = _request({"X-Forwarded-For": "1.1.1.1, 203.0.113.7"})
    assert client_ip(req) == "203.0.113.7"


def test_xff_spoofed_prefix_does_not_win():
    req = _request({"X-Forwarded-For": "evil, 10.9.9.9, 203.0.113.7"})
    assert client_ip(req) == "203.0.113.7"


def test_cf_header_wins_over_xff():
    req = _request({"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "1.1.1.1"})
    assert client_ip(req) == "203.0.113.7"


# authed requests key by user, anonymous ones by IP

def test_anonymous_keys_by_ip():
    assert client_key(_request({"CF-Connecting-IP": "203.0.113.7"})) == "ip:203.0.113.7"


def test_access_token_keys_by_user():
    token = create_access_token(42)
    assert client_key(_request({"Authorization": f"Bearer {token}"})) == "u:42"


def test_same_user_behind_different_ips_shares_one_key():
    token = create_access_token(42)
    hdr = {"Authorization": f"Bearer {token}"}
    a = _request({**hdr, "CF-Connecting-IP": "203.0.113.7"})
    b = _request({**hdr, "CF-Connecting-IP": "198.51.100.9"})
    assert client_key(a) == client_key(b) == "u:42"


def test_different_users_behind_one_nat_ip_do_not_share():
    nat = {"CF-Connecting-IP": "203.0.113.7"}
    one = _request({**nat, "Authorization": f"Bearer {create_access_token(1)}"})
    two = _request({**nat, "Authorization": f"Bearer {create_access_token(2)}"})
    assert client_key(one) != client_key(two)


def test_refresh_token_is_not_accepted_as_identity():
    token, _ = create_refresh_token(42)
    assert client_key(_request({"Authorization": f"Bearer {token}"})) == f"ip:{ALB}"


def test_garbage_and_forged_tokens_fall_back_to_ip():
    for value in ("Bearer not-a-jwt", "Bearer a.b.c", "Basic abc", "", "Bearer "):
        assert client_key(_request({"Authorization": value})) == f"ip:{ALB}"


def test_token_signed_with_another_secret_falls_back_to_ip():
    forged = jwt.encode({"sub": "999", "type": "access"}, "not-our-secret", algorithm="HS256")
    assert client_key(_request({"Authorization": f"Bearer {forged}"})) == f"ip:{ALB}"
