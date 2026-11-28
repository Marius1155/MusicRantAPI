import time

from redis.asyncio import Redis

from app.core.config import settings
from app.core.security import REFRESH_TOKEN_EXPIRE_DAYS

redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)

_REFRESH_TTL = REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


async def dispose_redis() -> None:
    """Drop pooled Redis connections, for the same reason dispose_engines() exists.

    redis.asyncio binds a pooled connection to the loop that opened it, and this client is
    module-level, so it outlives any single Celery task's asyncio.run() loop. Without this the
    first task in a worker process seeds the pool and every later one dies on "got Future
    attached to a different loop". The client stays usable: the pool reconnects on next use.
    """
    await redis.aclose(close_connection_pool=True)


# refresh tokens by jti, plus a per-user index for revoke-all
# (password change, logout-all, account deletion)

def _user_jtis_key(user_id: int) -> str:
    return f"user:{user_id}:refresh_jtis"


def _family_key(family: str) -> str:
    """The one live jti of a rotation chain (each refresh replaces it)."""
    return f"refresh_family:{family}"


def _grace_key(jti: str) -> str:
    return f"refresh_grace:{jti}"


REFRESH_GRACE_SEC = 30
REFRESH_PENDING = "pending"


async def store_refresh_token(jti: str, user_id: int, family: str | None = None) -> None:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.set(f"refresh:{jti}", f"{user_id}:{family or jti}", ex=_REFRESH_TTL)
        pipe.sadd(_user_jtis_key(user_id), jti)
        pipe.expire(_user_jtis_key(user_id), _REFRESH_TTL)
        pipe.set(_family_key(family or jti), jti, ex=_REFRESH_TTL)
        await pipe.execute()


# One atomic step per refresh attempt (D2). Outcomes:
#   claimed  - this request used the token; it must mint the next pair and publish it
#   pending  - another request claimed it a moment ago and is still minting
#   {json}   - claimed within the grace window: the pair already issued for it
#   reused   - an older token of a family whose current token is still live: two parties
#              hold copies of this session
#   invalid  - unknown, logged out, revoked or expired
# "reused" requires the family's current token to be live, so a token replayed after a
# logout, device removal or sign-out-everywhere is just invalid, not an alarm.
_CLAIM_REFRESH_LUA = """
if redis.call('DEL', KEYS[1]) == 1 then
  redis.call('SREM', KEYS[4], ARGV[1])
  redis.call('SET', KEYS[2], ARGV[3], 'EX', ARGV[2])
  return 'claimed'
end
local g = redis.call('GET', KEYS[2])
if g then return g end
local cur = redis.call('GET', KEYS[3])
if cur and cur ~= ARGV[1] and redis.call('EXISTS', 'refresh:' .. cur) == 1 then
  return 'reused'
end
return 'invalid'
"""


async def claim_refresh_token(jti: str, user_id: int, family: str) -> str:
    return await redis.eval(
        _CLAIM_REFRESH_LUA, 4,
        f"refresh:{jti}", _grace_key(jti), _family_key(family), _user_jtis_key(user_id),
        jti, REFRESH_GRACE_SEC, REFRESH_PENDING,
    )


async def publish_refresh_result(jti: str, result_json: str) -> None:
    """What a retry of the same token within the grace window gets back: the same pair."""
    await redis.set(_grace_key(jti), result_json, ex=REFRESH_GRACE_SEC)


async def read_refresh_result(jti: str) -> str | None:
    return await redis.get(_grace_key(jti))


async def release_refresh_claim(jti: str, user_id: int, family: str, ttl: int) -> None:
    """Undo a claim whose minting failed, so the phone's retry works instead of being
    treated as a replay."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.set(f"refresh:{jti}", f"{user_id}:{family}", ex=max(ttl, 1))
        pipe.sadd(_user_jtis_key(user_id), jti)
        pipe.set(_family_key(family), jti, ex=max(ttl, 1))
        pipe.delete(_grace_key(jti))
        await pipe.execute()


async def revoke_refresh_family(family: str, user_id: int) -> str | None:
    """End a rotation chain: delete its live token. Returns that token's jti (for the device
    row) or None if the chain had already ended."""
    live = await redis.getdel(_family_key(family))
    if live:
        await revoke_refresh_token(live, user_id)
    return live


async def revoke_refresh_token(jti: str, user_id: int | None = None) -> str | None:
    """Drop one refresh token and return its sign-in family (None if it was already gone).
    Pass the user so its jti also leaves their index: every rotation adds one, and the
    index's TTL is renewed on each, so it otherwise only grows."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.getdel(f"refresh:{jti}")
        if user_id is not None:
            pipe.srem(_user_jtis_key(user_id), jti)
        value = (await pipe.execute())[0]
    if value is None:
        return None
    # "{user}:{family}"; tokens stored before families existed hold just the user id
    _, _, family = str(value).partition(":")
    return family or jti


async def revoke_all_refresh_tokens(user_id: int) -> None:
    """Invalidate every refresh token for a user (forces re-login everywhere)."""
    key = _user_jtis_key(user_id)
    jtis = await redis.smembers(key)
    async with redis.pipeline(transaction=True) as pipe:
        for jti in jtis:
            pipe.delete(f"refresh:{jti}")
        pipe.delete(key)
        await pipe.execute()


# one-time codes (verification, password reset): HMAC-hashed in a Valkey hash
# with an attempt counter and TTL

def _emailverify_key(email: str) -> str:
    return f"emailverify:{email.lower()}"


def _pwreset_key(email: str) -> str:
    return f"pwreset:{email.lower()}"


def _emailchange_key(user_id: int) -> str:
    return f"emailchange:{user_id}"


def _cooldown_key(scope: str, ident: str) -> str:
    return f"{scope}:cooldown:{ident}"


async def _store_code(key: str, code_hash: str, extra: dict[str, str] | None = None) -> None:
    ttl = settings.EMAIL_CODE_TTL_MIN * 60
    mapping = {"hash": code_hash, "attempts": 0, **(extra or {})}
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(key)
        pipe.hset(key, mapping=mapping)
        pipe.expire(key, ttl)
        await pipe.execute()


async def _get_code(key: str) -> dict[str, str] | None:
    data = await redis.hgetall(key)
    return data or None


# Counts a guess only while the code still exists (a bare HINCRBY would recreate an expired
# key with no TTL). Returns the attempt number, or -1 when there is no code.
_CLAIM_ATTEMPT_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
return redis.call('HINCRBY', KEYS[1], 'attempts', 1)
"""


async def _claim_attempt(key: str) -> int:
    """Take one guess at a code, atomically, BEFORE it is compared. Checking the counter
    first and incrementing after let any number of parallel requests all read "0 attempts"
    and each get a guess; counting first caps guesses at the limit whatever the concurrency."""
    return int(await redis.eval(_CLAIM_ATTEMPT_LUA, 1, key))


# Email verification (signup)

async def store_verification_code(email: str, code_hash: str) -> None:
    await _store_code(_emailverify_key(email), code_hash)


async def get_verification_code(email: str) -> tuple[str, int] | None:
    data = await _get_code(_emailverify_key(email))
    return (data["hash"], int(data.get("attempts", 0))) if data else None


async def claim_verification_attempt(email: str) -> int:
    return await _claim_attempt(_emailverify_key(email))


async def clear_verification_code(email: str) -> None:
    await redis.delete(_emailverify_key(email))


# Password reset (logged-out)

async def store_password_reset_code(email: str, code_hash: str) -> None:
    await _store_code(_pwreset_key(email), code_hash)


async def get_password_reset_code(email: str) -> tuple[str, int] | None:
    data = await _get_code(_pwreset_key(email))
    return (data["hash"], int(data.get("attempts", 0))) if data else None


async def claim_password_reset_attempt(email: str) -> int:
    return await _claim_attempt(_pwreset_key(email))


async def clear_password_reset_code(email: str) -> None:
    await redis.delete(_pwreset_key(email))


# email change: also stores the pending new address

async def store_email_change_code(user_id: int, new_email: str, code_hash: str) -> None:
    await _store_code(_emailchange_key(user_id), code_hash, {"new_email": new_email.lower()})


async def get_email_change(user_id: int) -> tuple[str, str, int] | None:
    """Return (new_email, code_hash, attempts) for a pending change, or None."""
    data = await _get_code(_emailchange_key(user_id))
    if not data:
        return None
    return data["new_email"], data["hash"], int(data.get("attempts", 0))


async def claim_email_change_attempt(user_id: int) -> int:
    return await _claim_attempt(_emailchange_key(user_id))


async def clear_email_change(user_id: int) -> None:
    await redis.delete(_emailchange_key(user_id))


# Resend cooldowns (shared across code types via a scope label).

async def start_cooldown(scope: str, ident: str) -> None:
    await redis.set(_cooldown_key(scope, ident), 1, ex=settings.EMAIL_CODE_RESEND_COOLDOWN_SEC)


async def cooldown_remaining(scope: str, ident: str) -> int:
    ttl = await redis.ttl(_cooldown_key(scope, ident))
    return ttl if ttl and ttl > 0 else 0


# Outbound-email volume guards. Cooldowns pace repeats to one address; these bound the
# total, so a mailbomb can't burn the sending quota that real verification codes depend on.

async def claim_code_send(scope: str, ident: str, cap: int) -> bool:
    """Count one code send for an address; False once it has had `cap` in 24h."""
    key = f"{scope}:daily:{ident.lower()}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, 86400, nx=True)  # fixed window from the first send, never extended
        count, _ = await pipe.execute()
    return count <= cap


async def record_outbound_email() -> int:
    """Count one sent email in the current hour; returns the running total."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr("email:sent:hour")
        pipe.expire("email:sent:hour", 3600, nx=True)
        count, _ = await pipe.execute()
    return count


async def suppress_email(address: str, ttl_seconds: int) -> None:
    """Stop sending to an address that hard-bounced (protects sender reputation)."""
    await redis.set(f"email:suppressed:{address.lower()}", 1, ex=ttl_seconds)


async def is_email_suppressed(address: str) -> bool:
    return await redis.exists(f"email:suppressed:{address.lower()}") == 1


# Generic one-shot marker (atomic): True if newly claimed, False if already set.

async def mark_once(key: str, ttl_seconds: int) -> bool:
    return bool(await redis.set(key, 1, ex=ttl_seconds, nx=True))


# Notification push throttle (ephemeral; loss = at most a stray/missed buzz).

async def last_push_ts(key: str) -> float | None:
    """Unix ts of the last push for a (recipient,type,target), or None."""
    val = await redis.get(key)
    return float(val) if val is not None else None


async def mark_pushed(key: str, ttl_seconds: int) -> None:
    await redis.set(key, time.time(), ex=ttl_seconds)


async def push_cap_ok(recipient_id: int, limit: int, window_sec: int) -> bool:
    """Global per-recipient push cap (fixed window). True if under the cap."""
    key = f"pushcap:{recipient_id}"
    # EXPIRE NX with the INCR: a key stranded without a TTL would mute this person's pushes for good.
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_sec, nx=True)
        n, _ = await pipe.execute()
    return n <= limit
