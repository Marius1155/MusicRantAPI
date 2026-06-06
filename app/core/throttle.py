"""Distributed token-bucket rate limiter on Valkey/Redis (atomic via Lua)."""
from __future__ import annotations

import time

import redis.asyncio as aioredis

from app.core.config import settings

# Refill `rate` tokens/sec up to `capacity`; consume `requested`. Returns 1 if allowed.
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil then
    tokens = capacity
    ts = now
end

local delta = math.max(0, now - ts) / 1000.0
tokens = math.min(capacity, tokens + delta * rate)

local allowed = 0
if tokens >= requested then
    tokens = tokens - requested
    allowed = 1
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, 60000)
return allowed
"""

async def acquire(key: str, rate: float, capacity: float, requested: float = 1.0) -> bool:
    """Take `requested` tokens from bucket `key`; True if allowed.

    Fresh client per call: each Celery task runs in its own event loop, so a pooled
    connection from another loop can't be reused.
    """
    now_ms = int(time.time() * 1000)
    client = aioredis.from_url(settings.REDIS_URL, encoding="utf-8", decode_responses=True)
    try:
        allowed = await client.eval(
            _TOKEN_BUCKET_LUA, 1, key, rate, capacity, now_ms, requested
        )
        return bool(allowed)
    finally:
        await client.aclose()
