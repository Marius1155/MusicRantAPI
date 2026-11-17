import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from passlib.context import CryptContext
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
REFRESH_TOKEN_EXPIRE_DAYS = 60

VERIFICATION_CODE_LENGTH = 6
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

# a few of the most-guessed passwords; strength check below handles the rest
_COMMON_PASSWORDS = frozenset(
    {
        "password", "password1", "12345678", "123456789", "1234567890",
        "qwerty", "qwertyuiop", "11111111", "00000000", "iloveyou",
        "abc123456", "password123", "letmein1", "welcome1", "admin123",
    }
)


def hash_password(password: str) -> str:
    return _pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return _pwd_context.verify(plain, hashed)


async def hash_password_async(password: str) -> str:
    """bcrypt is a few hundred ms of pure CPU; on the event loop it stalls every other
    request and socket for that long, so request handlers use these instead."""
    return await run_in_threadpool(hash_password, password)


async def verify_password_async(plain: str, hashed: str) -> bool:
    return await run_in_threadpool(verify_password, plain, hashed)


def create_access_token(user_id: int) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode(
        {"sub": str(user_id), "type": "access", "exp": expire},
        settings.SECRET_KEY,
        algorithm=ALGORITHM,
    )


def create_refresh_token(user_id: int) -> tuple[str, str]:
    jti = str(uuid4())
    expire = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    token = jwt.encode(
        {"sub": str(user_id), "type": "refresh", "jti": jti, "exp": expire},
        settings.SECRET_KEY,
        algorithm=ALGORITHM,
    )
    return token, jti


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])


# Email-verification codes


def generate_verification_code() -> str:
    """A cryptographically-random zero-padded numeric code, e.g. '047213'."""
    upper = 10**VERIFICATION_CODE_LENGTH
    return str(secrets.randbelow(upper)).zfill(VERIFICATION_CODE_LENGTH)


def hash_verification_code(code: str) -> str:
    """Keyed HMAC of a code; we store this in Valkey, never the raw code."""
    return hmac.new(settings.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()


def verify_verification_code(code: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_verification_code(code), hashed)


# Password strength (server-side backstop; the client validates first)


def validate_password_strength(password: str) -> None:
    """Raise ValueError with a user-facing message if the password is too weak."""
    if len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise ValueError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters.")
    if password.lower() in _COMMON_PASSWORDS:
        raise ValueError("That password is too common; pick something less guessable.")
    if not any(c.isalpha() for c in password):
        raise ValueError("Password must contain at least one letter.")
    if not any(c.isdigit() for c in password):
        raise ValueError("Password must contain at least one number.")