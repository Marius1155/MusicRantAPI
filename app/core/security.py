import hashlib
import hmac
import secrets
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import bcrypt
import jwt
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

# Argon2id at OWASP's minimum (19 MiB, 2 passes): memory-hard, so GPU cracking gains far less
# than against bcrypt, and the whole password counts (bcrypt reads 72 bytes). ~16ms on an M-series core.
_argon2 = Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1)
# 19 MiB each: cap concurrent hashes so a burst of logins can't take the 1 GB task down.
_hash_slots = threading.BoundedSemaphore(4)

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
    with _hash_slots:
        return _argon2.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    if _argon2.identify(hashed):
        try:
            with _hash_slots:
                return _argon2.verify(plain, hashed)
        except PwdlibError:
            return False
    if hashed.startswith(("$2a$", "$2b$", "$2y$")):
        # Hashes from before 2026-11 (passlib bcrypt). passlib cut input at 72 bytes and
        # bcrypt 5 refuses longer input, so cut it the same way. Replaced at the next login.
        try:
            return bcrypt.checkpw(plain.encode()[:72], hashed.encode())
        except ValueError:
            return False
    return False


def password_needs_rehash(hashed: str) -> bool:
    """True for old bcrypt hashes and Argon2 hashes with other settings."""
    return not _argon2.identify(hashed) or _argon2.check_needs_rehash(hashed)


async def hash_password_async(password: str) -> str:
    """Hashing is CPU and memory work; on the event loop it stalls every other request and
    socket for that long, so request handlers use these instead."""
    return await run_in_threadpool(hash_password, password)


async def verify_password_async(plain: str, hashed: str) -> bool:
    return await run_in_threadpool(verify_password, plain, hashed)


def create_access_token(user_id: int, family: str | None = None) -> str:
    """`iat` and `fam` let a revocation reach tokens already issued (services/sessions)."""
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    claims = {"sub": str(user_id), "type": "access", "iat": now, "exp": expire}
    if family:
        claims["fam"] = family
    return jwt.encode(
        claims,
        settings.SECRET_KEY,
        algorithm=ALGORITHM,
    )


def create_refresh_token(user_id: int, family: str | None = None) -> tuple[str, str]:
    """(token, jti). `fam` names the chain of rotations that started at one sign-in; a fresh
    sign-in starts a new family named after its first jti. Used for reuse detection (D2)."""
    jti = str(uuid4())
    expire = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    token = jwt.encode(
        {"sub": str(user_id), "type": "refresh", "jti": jti, "fam": family or jti, "exp": expire},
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