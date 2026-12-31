"""Usernames staff hold for someone. Whoever has the reservation's password can take the name.

An email signup only holds its claim (`claimed_by_id`) until the address is verified: if the
signup is pruned, the foreign key clears it and the name is reserved again.
"""
import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.user import ReservedUsername, User
from app.services import moderation

# Never available to anyone unless a superuser reserves them (routing / impersonation).
PROTECTED_USERNAMES = frozenset(
    {"admin", "administrator", "root", "support", "help", "api", "me",
     "musicrant", "stars", "official", "moderator", "mod", "system", "null"}
)

NEEDS_PASSWORD = "This username is reserved. Enter its password to claim it."
WRONG_PASSWORD = "That's not the password for this reserved username."

# no 0/O, 1/l/I: these get read out and typed by hand
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def _fernet() -> Fernet:
    # Staff can read these passwords back, so they're encrypted rather than hashed. Rotating
    # SECRET_KEY makes them unreadable: those names have to be released and reserved again.
    key = hashlib.sha256(f"reserved-username:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def new_password() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(16))


def seal(password: str) -> str:
    return _fernet().encrypt(password.encode()).decode()


def unseal(sealed: str) -> str | None:
    try:
        return _fernet().decrypt(sealed.encode()).decode()
    except (InvalidToken, ValueError):
        return None


async def find(db: AsyncSession, username: str) -> ReservedUsername | None:
    return await db.scalar(
        select(ReservedUsername).where(func.lower(ReservedUsername.username) == username.lower())
    )


async def is_held(db: AsyncSession, username: str) -> bool:
    """Reserved or protected, so never handed out automatically."""
    return username.lower() in PROTECTED_USERNAMES or await find(db, username) is not None


async def check_claim(db: AsyncSession, username: str, password: str | None) -> ReservedUsername | None:
    """The reservation being claimed, or None for an ordinary name. 409 if it can't be taken."""
    row = await find(db, username)
    if row is None:
        if username.lower() in PROTECTED_USERNAMES:
            raise HTTPException(status.HTTP_409_CONFLICT, "That username isn't available.")
        return None
    given = (password or "").strip()
    if not given:
        raise HTTPException(status.HTTP_409_CONFLICT, NEEDS_PASSWORD)
    actual = unseal(row.password_sealed)
    if actual is None or not hmac.compare_digest(given.encode(), actual.encode()):
        raise HTTPException(status.HTTP_409_CONFLICT, WRONG_PASSWORD)
    return row


async def hold_claim(db: AsyncSession, user: User, row: ReservedUsername | None) -> None:
    """Tie the claim to an unverified signup, letting go of any other name it held."""
    await db.execute(
        update(ReservedUsername).where(ReservedUsername.claimed_by_id == user.id)
        .values(claimed_by_id=None)
    )
    if row is not None:
        row.claimed_by_id = user.id


async def finish_claim(db: AsyncSession, user: User, row: ReservedUsername) -> None:
    """The name is theirs for good: drop the reservation and note it in the admin log."""
    moderation.log_action(db, None, "username.claim", "users", user.id, f"@{row.username}")
    await db.delete(row)


async def finish_held_claims(db: AsyncSession, user: User) -> None:
    rows = await db.scalars(select(ReservedUsername).where(ReservedUsername.claimed_by_id == user.id))
    for row in rows.all():
        await finish_claim(db, user, row)
