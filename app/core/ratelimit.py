"""Valkey rate limiting: an IP-keyed per-route limiter plus a login lockout
keyed by identifier. App-level backup to Cloudflare's edge limiting.
"""
from __future__ import annotations

from fastapi import HTTPException, Request, status

from app.core.config import settings
from app.core.redis import redis


def client_ip(request: Request) -> str:
    """Real client IP from the proxy headers (Cloudflare, then ALB)."""
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        return cf.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _hit(key: str, limit: int, window: int) -> tuple[bool, int]:
    """Increment a fixed-window counter; return (allowed, retry_after_seconds)."""
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, window)
    if count > limit:
        ttl = await redis.ttl(key)
        return False, max(ttl, 1)
    return True, 0


def rate_limit(limit: int, window: int, scope: str):
    """Dependency factory: at most `limit` requests per `window` seconds per IP."""

    async def dependency(request: Request) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        allowed, retry_after = await _hit(f"rl:{scope}:{client_ip(request)}", limit, window)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down.",
                headers={"Retry-After": str(retry_after)},
            )

    return dependency


# login lockout, keyed by the lowercased identifier

def _login_key(identifier: str) -> str:
    return f"loginfail:{identifier.lower()}"


async def login_lock_remaining(identifier: str) -> int:
    """Seconds the identifier is locked for (0 if not locked)."""
    if not settings.RATE_LIMIT_ENABLED:
        return 0
    key = _login_key(identifier)
    count = await redis.get(key)
    if count is not None and int(count) >= settings.LOGIN_MAX_FAILURES:
        ttl = await redis.ttl(key)
        return ttl if ttl and ttl > 0 else 0
    return 0


async def register_login_failure(identifier: str) -> None:
    key = _login_key(identifier)
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, settings.LOGIN_LOCKOUT_SECONDS)


async def clear_login_failures(identifier: str) -> None:
    await redis.delete(_login_key(identifier))
