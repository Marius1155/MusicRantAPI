"""Block / mute endpoints. Block is mutually severing (removes follows, prevents
interaction, hides both ways); mute is one-directional and silent."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.models.user import User, UserBlock, UserMute, user_follows
from app.schemas.notification import RelationshipListResponse, UserSummary
from app.schemas.profile import ConnectionsResponse, ConnectionUser
from app.services.counters import bump_follow_counts
from app.services.relationships import hidden_user_ids_select, is_blocked_either
from app.workers.notification_tasks import enqueue_follow_notification

router = APIRouter(prefix="/users", tags=["relationships"])


async def _target(db: AsyncSession, user_id: int, me: User) -> User:
    if user_id == me.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't do that to yourself.")
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    return user


async def _unfollow(db: AsyncSession, follower: User, followed: User) -> None:
    res = await db.execute(
        delete(user_follows).where(
            user_follows.c.follower_id == follower.id, user_follows.c.followed_id == followed.id
        )
    )
    if res.rowcount:
        await bump_follow_counts(db, follower.id, followed.id, -1)


# Follow / unfollow / followers / following

# A new follow notifies its target, so follow/unfollow churn is a notification pump.
@router.post("/{user_id}/follow", status_code=204,
             dependencies=[Depends(rate_limit(60, 60, "follow"))])
async def follow_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    target = await _target(db, user_id, current_user)
    if await is_blocked_either(db, current_user.id, user_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't follow this user.")
    res = await db.execute(
        pg_insert(user_follows)
        .values(follower_id=current_user.id, followed_id=user_id)
        .on_conflict_do_nothing()
    )
    if res.rowcount:
        await bump_follow_counts(db, current_user.id, user_id, 1)
    await db.commit()
    if res.rowcount:
        enqueue_follow_notification(current_user.id, user_id)


@router.delete("/{user_id}/follow", status_code=204)
async def unfollow_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    target = await db.get(User, user_id)
    if target is not None:
        await _unfollow(db, current_user, target)
    await db.commit()


@router.delete("/{user_id}/follower", status_code=204)
async def remove_follower(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Remove someone from your followers (they stop following you)."""
    other = await db.get(User, user_id)
    if other is not None:
        await _unfollow(db, other, current_user)
    await db.commit()


async def _connections(
    db: AsyncSession, viewer_id: int, *, listed_is, anchor_is, anchor_id: int, limit: int, offset: int
) -> ConnectionsResponse:
    """List one side of a follow edge, putting people the viewer follows first.
    listed_is/anchor_is are the user_follows columns the listed user / the profile occupy."""
    # Same visibility as the profile itself: gone, deactivated or blocked either way is a 404.
    anchor = await db.get(User, anchor_id)
    if anchor is None or not anchor.is_active or (
        anchor_id != viewer_id and await is_blocked_either(db, viewer_id, anchor_id)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    vf = user_follows.alias("vf")
    viewer_follows = vf.c.follower_id.isnot(None)
    rows = (await db.execute(
        select(User, viewer_follows.label("is_following"))
        .join(user_follows, listed_is == User.id)
        .outerjoin(vf, and_(vf.c.follower_id == viewer_id, vf.c.followed_id == User.id))
        .where(anchor_is == anchor_id, User.is_active.is_(True), User.id.not_in(hidden_user_ids_select(viewer_id)))
        .order_by(viewer_follows.desc(), User.username)
        .limit(limit + 1).offset(offset)
    )).all()
    has_more = len(rows) > limit
    items = [
        ConnectionUser(
            id=u.id, username=u.username, display_name=u.display_name,
            profile_picture=u.profile_picture, subscription_tier=u.subscription_tier,
            is_following=bool(isf),
        )
        for u, isf in rows[:limit]
    ]
    return ConnectionsResponse(items=items, next_cursor=offset + limit if has_more else None)


@router.get("/{user_id}/followers", response_model=ConnectionsResponse)
async def list_followers(
    user_id: int,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """People who follow this user (the ones you follow shown first)."""
    return await _connections(
        db, current_user.id,
        listed_is=user_follows.c.follower_id, anchor_is=user_follows.c.followed_id,
        anchor_id=user_id, limit=limit, offset=offset,
    )


@router.get("/{user_id}/following", response_model=ConnectionsResponse)
async def list_following(
    user_id: int,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """People this user follows (the ones you follow shown first)."""
    return await _connections(
        db, current_user.id,
        listed_is=user_follows.c.followed_id, anchor_is=user_follows.c.follower_id,
        anchor_id=user_id, limit=limit, offset=offset,
    )


@router.post("/{user_id}/block", status_code=204)
async def block_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    target = await _target(db, user_id, current_user)
    await db.execute(
        pg_insert(UserBlock).values(blocker_id=current_user.id, blocked_id=user_id).on_conflict_do_nothing()
    )
    # Block severs the relationship both ways.
    await _unfollow(db, current_user, target)
    await _unfollow(db, target, current_user)
    await db.commit()


@router.delete("/{user_id}/block", status_code=204)
async def unblock_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await db.execute(
        delete(UserBlock).where(UserBlock.blocker_id == current_user.id, UserBlock.blocked_id == user_id)
    )
    await db.commit()


@router.get("/me/blocks", response_model=RelationshipListResponse)
async def list_blocks(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    rows = (await db.execute(
        select(User).join(UserBlock, UserBlock.blocked_id == User.id)
        .where(UserBlock.blocker_id == current_user.id).order_by(UserBlock.created_at.desc())
    )).scalars().all()
    return RelationshipListResponse(items=[UserSummary.model_validate(u) for u in rows])


@router.post("/{user_id}/mute", status_code=204)
async def mute_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await _target(db, user_id, current_user)
    await db.execute(
        pg_insert(UserMute).values(muter_id=current_user.id, muted_id=user_id).on_conflict_do_nothing()
    )
    await db.commit()


@router.delete("/{user_id}/mute", status_code=204)
async def unmute_user(
    user_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await db.execute(
        delete(UserMute).where(UserMute.muter_id == current_user.id, UserMute.muted_id == user_id)
    )
    await db.commit()


@router.get("/me/mutes", response_model=RelationshipListResponse)
async def list_mutes(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    rows = (await db.execute(
        select(User).join(UserMute, UserMute.muted_id == User.id)
        .where(UserMute.muter_id == current_user.id).order_by(UserMute.created_at.desc())
    )).scalars().all()
    return RelationshipListResponse(items=[UserSummary.model_validate(u) for u in rows])
