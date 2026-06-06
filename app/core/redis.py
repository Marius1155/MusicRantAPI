from redis.asyncio import Redis

from app.core.config import settings
from app.core.security import REFRESH_TOKEN_EXPIRE_DAYS

redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)

_REFRESH_TTL = REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


async def store_refresh_token(jti: str, user_id: int) -> None:
    await redis.set(f"refresh:{jti}", user_id, ex=_REFRESH_TTL)


async def is_refresh_token_valid(jti: str) -> bool:
    return await redis.exists(f"refresh:{jti}") == 1


async def revoke_refresh_token(jti: str) -> None:
    await redis.delete(f"refresh:{jti}")