"""Ending sessions so it reaches access tokens already issued (audit D3).

Access JWTs are stateless for 30 minutes. Two columns on the user row, which every
authenticated request loads anyway, make a revocation take effect on the next request:
`sessions_revoked_at` (every token issued before it) and `revoked_sessions` (single sign-in
families ended within the last access-token lifetime). Open sockets are closed through the
user's realtime channel.
"""
import time

from sqlalchemy import func, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import realtime
from app.core.refresh_tokens import revoke_all_refresh_tokens
from app.core.security import ACCESS_TOKEN_EXPIRE_MINUTES
from app.models.user import User

# An entry only has to outlive the access tokens of its family.
_KEEP_SEC = ACCESS_TOKEN_EXPIRE_MINUTES * 60 + 60

# Never sent to a phone: ConnectionManager closes the matching sockets instead.
EV_SESSION_REVOKED = "_session_revoked"


def access_token_revoked(user: User, payload: dict) -> bool:
    iat = int(payload.get("iat") or 0)
    if user.sessions_revoked_at is not None and iat < int(user.sessions_revoked_at.timestamp()):
        return True
    family = payload.get("fam")
    return bool(family and user.revoked_sessions and family in user.revoked_sessions)


async def end_all_sessions(db: AsyncSession, user_id: int) -> None:
    """Sign the user out everywhere: refresh tokens, access tokens and open sockets."""
    await revoke_all_refresh_tokens(user_id)
    await db.execute(update(User).where(User.id == user_id).values(sessions_revoked_at=func.now()))
    await db.commit()
    await _close_sockets(user_id, {"before": time.time()})


# One statement, so two sign-outs at once cannot overwrite each other's entry; entries
# older than _KEEP_SEC are dropped on the way.
_ADD_REVOKED_SESSION = text("""
UPDATE users SET revoked_sessions = COALESCE(
    (SELECT jsonb_object_agg(key, value) FROM jsonb_each(users.revoked_sessions)
     WHERE (value)::float8 > :cutoff),
    '{}'::jsonb
) || jsonb_build_object(CAST(:family AS text), CAST(:now AS float8))
WHERE id = :user_id
""")


async def end_session(db: AsyncSession, user_id: int, family: str | None) -> None:
    """Make one sign-in's access tokens and sockets stop working now. The caller has already
    revoked its refresh token."""
    if not family:
        return
    now = time.time()
    await db.execute(
        _ADD_REVOKED_SESSION,
        {"cutoff": now - _KEEP_SEC, "family": family, "now": now, "user_id": user_id},
    )
    await db.commit()
    await _close_sockets(user_id, {"family": family})


async def _close_sockets(user_id: int, match: dict) -> None:
    try:
        await realtime.publish(user_id, {"type": EV_SESSION_REVOKED, **match})
    except Exception:
        pass  # sockets still close when their token expires
