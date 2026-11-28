"""Device/session registry: one Postgres row per logged-in device.

Holds device identity + FCM token, enforces the per-user session cap, and revokes
the matching jti in Valkey whenever a row is dropped.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import revoke_refresh_token
from app.services.sessions import end_session
from app.models.user import Device
from app.schemas.auth import DeviceInfo


async def register_device(
    db: AsyncSession, user_id: int, jti: str, device: DeviceInfo | None
) -> None:
    """Upsert the session row for a login. Same device_id reuses its row; a new
    device past the cap evicts the oldest."""
    device_id = (device.device_id if device and device.device_id else jti)
    existing = await db.scalar(
        select(Device).where(Device.user_id == user_id, Device.device_id == device_id)
    )
    await _release_push_token(db, user_id, device_id, device)
    if existing is not None:
        # Logging in again on the same device replaces its session. The old refresh token
        # must die with it: it used to stay valid for 60 days with no row left to revoke it by.
        if existing.refresh_jti and existing.refresh_jti != jti:
            await end_session(db, user_id, await revoke_refresh_token(existing.refresh_jti, user_id))
        existing.refresh_jti = jti
        existing.last_seen_at = datetime.now(timezone.utc)
        if device:
            _apply_device_meta(existing, device)
    else:
        await _enforce_device_cap(db, user_id)
        row = Device(user_id=user_id, device_id=device_id, refresh_jti=jti)
        if device:
            _apply_device_meta(row, device)
        db.add(row)
    await db.commit()


async def _release_push_token(
    db: AsyncSession, user_id: int, device_id: str, device: DeviceInfo | None
) -> None:
    """A push token belongs to one phone, so it can sit on one session only. Without this a
    phone whose previous account never logged out cleanly kept receiving that account's
    notifications after someone else signed in on it."""
    token = device.fcm_token if device else None
    if not token:
        return
    await db.execute(
        update(Device)
        .where(Device.fcm_token == token,
               ~((Device.user_id == user_id) & (Device.device_id == device_id)))
        .values(fcm_token=None)
    )


async def rotate_device(
    db: AsyncSession, old_jti: str, new_jti: str, device: DeviceInfo | None = None
) -> None:
    """Point the session at the rotated refresh jti (called on /auth/refresh)."""
    row = await db.scalar(select(Device).where(Device.refresh_jti == old_jti))
    if row is not None:
        await _release_push_token(db, row.user_id, row.device_id, device)
        row.refresh_jti = new_jti
        row.last_seen_at = datetime.now(timezone.utc)
        if device:
            _apply_device_meta(row, device)
        await db.commit()


async def remove_device_by_jti(db: AsyncSession, jti: str) -> None:
    await db.execute(delete(Device).where(Device.refresh_jti == jti))
    await db.commit()


async def remove_all_devices(db: AsyncSession, user_id: int) -> None:
    await db.execute(delete(Device).where(Device.user_id == user_id))
    await db.commit()


async def list_devices(db: AsyncSession, user_id: int) -> list[Device]:
    result = await db.execute(
        select(Device).where(Device.user_id == user_id).order_by(Device.last_seen_at.desc())
    )
    return list(result.scalars().all())


async def revoke_device(db: AsyncSession, user_id: int, device_pk: int) -> bool:
    """Revoke one session by its row id (also kills its refresh token in Valkey)."""
    row = await db.scalar(
        select(Device).where(Device.id == device_pk, Device.user_id == user_id)
    )
    if row is None:
        return False
    family = await revoke_refresh_token(row.refresh_jti, user_id)
    await db.delete(row)
    await db.commit()
    await end_session(db, user_id, family)
    return True


async def update_fcm_token(
    db: AsyncSession, user_id: int, device_id: str, fcm_token: str
) -> bool:
    """Update a device's push token out-of-band (FCM tokens rotate on the client)."""
    row = await db.scalar(
        select(Device).where(Device.user_id == user_id, Device.device_id == device_id)
    )
    if row is None:
        return False
    await db.execute(
        update(Device).where(Device.fcm_token == fcm_token, Device.id != row.id).values(fcm_token=None)
    )
    row.fcm_token = fcm_token
    row.last_seen_at = datetime.now(timezone.utc)
    await db.commit()
    return True


async def get_user_fcm_tokens(db: AsyncSession, user_id: int) -> list[str]:
    """All registered push tokens for a user's devices (for notification fan-out)."""
    result = await db.execute(
        select(Device.fcm_token).where(
            Device.user_id == user_id, Device.fcm_token.is_not(None)
        )
    )
    return [t for (t,) in result.all() if t]


async def clear_fcm_tokens(db: AsyncSession, tokens: list[str]) -> None:
    """Null out push tokens FCM reported as dead (keeps the session row intact)."""
    if not tokens:
        return
    await db.execute(
        update(Device).where(Device.fcm_token.in_(tokens)).values(fcm_token=None)
    )
    await db.commit()


async def _enforce_device_cap(db: AsyncSession, user_id: int) -> None:
    count = await db.scalar(
        select(func.count()).select_from(Device).where(Device.user_id == user_id)
    )
    if count is None or count < settings.MAX_DEVICES_PER_USER:
        return
    # drop the oldest sessions so the new one fits under the cap
    overflow = count - settings.MAX_DEVICES_PER_USER + 1
    oldest = await db.execute(
        select(Device).where(Device.user_id == user_id)
        .order_by(Device.last_seen_at.asc()).limit(overflow)
    )
    for row in oldest.scalars().all():
        await end_session(db, user_id, await revoke_refresh_token(row.refresh_jti, user_id))
        await db.delete(row)


def _apply_device_meta(row: Device, device: DeviceInfo) -> None:
    if device.platform is not None:
        row.platform = device.platform
    if device.device_name is not None:
        row.device_name = device.device_name
    if device.fcm_token is not None:
        row.fcm_token = device.fcm_token
