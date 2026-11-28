"""Valkey rate limiting: an IP-keyed per-route limiter plus a login lockout
keyed by identifier. App-level backup to Cloudflare's edge limiting.
"""
from __future__ import annotations

from ipaddress import ip_address, ip_network

import jwt
from fastapi import HTTPException, Request, status

from app.core.config import settings
from app.core.redis import redis
from app.core.security import decode_token

_TRUSTED_PROXIES = [
    ip_network(c.strip()) for c in settings.TRUSTED_PROXY_CIDRS.split(",") if c.strip()
]


def _is_trusted_proxy(host: str) -> bool:
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXIES if net.version == addr.version)


def client_ip(request: Request) -> str:
    """Real client IP, from proxy headers only when the peer is a trusted proxy."""
    peer = request.client.host if request.client else "unknown"
    # Headers are caller-supplied text; believe them only when a proxy we trust is relaying.
    if not _is_trusted_proxy(peer):
        return peer
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        return cf.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        # Proxies append as a request travels, so the rightmost entry is the one our own
        # infrastructure wrote; everything left of it came from the caller.
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return peer


def _token_subject(request: Request) -> str | None:
    """User id from a valid bearer access token, or None if there isn't one."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    try:
        payload = decode_token(auth[7:].strip())
    except jwt.PyJWTError:
        return None
    if payload.get("type") == "refresh":
        return None
    sub = payload.get("sub")
    return str(sub) if sub is not None else None


def client_key(request: Request) -> str:
    """Limiter identity: the authenticated user if there is one, else the IP.

    Carrier NAT puts thousands of mobile users behind one address, so IP-keyed limits
    on authed routes make strangers throttle each other; a user id also can't be shed
    by rotating IPs. Unauthenticated routes have no better key than the address.
    """
    sub = _token_subject(request)
    return f"u:{sub}" if sub else f"ip:{client_ip(request)}"


async def _hit(key: str, limit: int, window: int) -> tuple[bool, int]:
    """Increment a fixed-window counter; return (allowed, retry_after_seconds)."""
    # EXPIRE NX on every hit, not just the first: a crash between INCR and EXPIRE
    # would strand the key with no TTL, wedging it at 429 forever.
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window, nx=True)
        count, _ = await pipe.execute()
    if count > limit:
        ttl = await redis.ttl(key)
        return False, max(ttl, 1)
    return True, 0


def rate_limit(limit: int, window: int, scope: str):
    """Dependency factory: at most `limit` requests per `window` seconds per IP."""

    async def dependency(request: Request) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        allowed, retry_after = await _hit(f"rl:{scope}:{client_key(request)}", limit, window)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down.",
                headers={"Retry-After": str(retry_after)},
            )

    return dependency


# Login protection (audit D4). Failures are counted twice:
# - per account (any IP): past LOGIN_MAX_FAILURES every attempt needs a solved captcha.
#   Nothing is locked, so knowing someone's username is not enough to keep them out.
# - per account and IP: past LOGIN_IP_MAX_FAILURES that IP is locked out of that account.
#   A troll locks only their own address; captcha-farm guessing still hits a wall.

def _login_key(identifier: str) -> str:
    return f"loginfail:{identifier.lower()}"


def _login_ip_key(identifier: str, ip: str) -> str:
    return f"loginfail:{identifier.lower()}:{ip}"


async def login_ip_lock_remaining(identifier: str, ip: str) -> int:
    """Seconds this IP is locked out of this account (0 if not locked)."""
    if not settings.RATE_LIMIT_ENABLED:
        return 0
    key = _login_ip_key(identifier, ip)
    count = await redis.get(key)
    if count is not None and int(count) >= settings.LOGIN_IP_MAX_FAILURES:
        ttl = await redis.ttl(key)
        return ttl if ttl and ttl > 0 else 0
    return 0


async def login_needs_captcha(identifier: str) -> bool:
    if not settings.RATE_LIMIT_ENABLED:
        return False
    count = await redis.get(_login_key(identifier))
    return count is not None and int(count) >= settings.LOGIN_MAX_FAILURES


async def register_login_failure(identifier: str, ip: str) -> None:
    key, ip_key = _login_key(identifier), _login_ip_key(identifier, ip)
    # INCR and EXPIRE in one transaction: a stranded key without a TTL would never clear.
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        # renewed on each failure: the captcha stays on while an attack continues
        pipe.expire(key, settings.LOGIN_LOCKOUT_SECONDS)
        pipe.incr(ip_key)
        pipe.expire(ip_key, settings.LOGIN_LOCKOUT_SECONDS, nx=True)
        await pipe.execute()


async def clear_login_failures(identifier: str, ip: str) -> None:
    await redis.delete(_login_key(identifier), _login_ip_key(identifier, ip))
