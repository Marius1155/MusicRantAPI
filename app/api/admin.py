"""Staff-only account tools: find a user, suspend or close them, change a role, read the log.

Content moderation lives with the content it moderates (covers.py, reports.py, song_merges.py);
this module owns the user record itself plus the overview that ties the queues together.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import _safe_security_email, _username_taken, require_staff
from app.core.ratelimit import rate_limit
from app.core.security import hash_password_async
from app.core.database import get_db
from app.services.sessions import end_all_sessions
from app.models.media import Cover, CoverStatus
from app.models.moderation import AdminAction
from app.models.social import MergeStatus, Report, ReportStatus, SongMergeRequest
from app.models.user import ReservedUsername, SubscriptionStatus, User, UserRole
from app.schemas.admin import (
    AdminActionListResponse,
    AdminActionResponse,
    AdminOverviewResponse,
    AdminPasswordResetRequest,
    AdminPasswordResetResponse,
    AdminUserListResponse,
    AdminUserResponse,
    CloseAccountRequest,
    ReservedUsernameListResponse,
    ReservedUsernameResponse,
    ReserveUsernameRequest,
    RoleChangeRequest,
    SuspendRequest,
)
from app.services import moderation, reserved_usernames
from app.services.devices import remove_all_devices
from app.workers import search_tasks
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)

router = APIRouter(tags=["admin"])


def _notify(user_id: int | None, title: str, body: str, data: dict) -> None:
    """Best-effort push; an admin action never fails because the broker hiccuped."""
    if not user_id:
        return
    try:
        enqueue_push(user_id, title, body, data)
    except Exception:  # pragma: no cover - fire-and-forget
        logger.warning("admin action push failed for user %s", user_id)


def _user_row(user: User, names: dict[int, str]) -> AdminUserResponse:
    source = moderation.premium_source(user)
    return AdminUserResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        profile_picture=user.profile_picture,
        role=user.role,
        created_at=user.created_at,
        is_active=user.is_active,
        is_verified=user.is_verified,
        is_suspended=user.is_suspended,
        suspended_until=user.suspended_until,
        suspended_at=user.suspended_at,
        suspension_reason=user.suspension_reason,
        suspended_by_id=user.suspended_by_id,
        suspended_by_username=names.get(user.suspended_by_id),
        deleted_at=user.deleted_at,
        closed_reason=user.closed_reason,
        subscription_tier=user.subscription_tier,
        subscription_status=user.subscription_status,
        subscription_expires_at=user.subscription_expires_at,
        is_founder=user.is_founder,
        premium_source=source,
        premium_source_label=moderation.PREMIUM_SOURCE_LABELS[source],
        comped_by_id=user.comped_by_id,
        comped_by_username=names.get(user.comped_by_id),
        comped_at=user.comped_at,
        comp_reason=user.comp_reason,
        last_purchase_price=user.last_purchase_price,
        last_purchase_currency=user.last_purchase_currency,
        purchase_offer_code=user.purchase_offer_code,
        followers_count=user.followers_count,
        reviews_count=user.reviews_count,
    )


async def _get_user(user_id: int, db: AsyncSession) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    return user


async def _respond(user: User, db: AsyncSession) -> AdminUserResponse:
    names = await moderation.usernames(db, {user.suspended_by_id, user.comped_by_id})
    return _user_row(user, names)


@router.get("/admin/overview", response_model=AdminOverviewResponse)
async def overview(
    _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    """Queue depths for the admin home screen, so staff know what needs attention."""
    from app.api.reports import DATA_TYPES, MODERATION_TYPES

    async def count(model, *where):
        return await db.scalar(select(func.count()).select_from(model).where(*where)) or 0

    return AdminOverviewResponse(
        pending_covers=await count(Cover, Cover.status == CoverStatus.PENDING),
        pending_moderation_reports=await count(
            Report, Report.status == ReportStatus.PENDING,
            Report.content_type.in_(MODERATION_TYPES),
        ),
        pending_data_reports=await count(
            Report, Report.status == ReportStatus.PENDING,
            Report.content_type.in_(DATA_TYPES),
        ),
        pending_song_merges=await count(
            SongMergeRequest, SongMergeRequest.status == MergeStatus.PENDING,
        ),
        suspended_users=await count(User, User.is_suspended.is_(True)),
        comped_users=await count(
            User, User.subscription_status == SubscriptionStatus.COMPED,
        ),
        pending_contributors=await _pending_contributor_count(db),
    )


async def _pending_contributor_count(db: AsyncSession) -> int:
    from app.models.social import ContributorReview
    from app.services.youtube_budget import quota_day
    return await db.scalar(
        select(func.count()).select_from(ContributorReview)
        .join(User, User.id == ContributorReview.user_id)
        .where(ContributorReview.day == quota_day(), ContributorReview.decision.is_(None),
               User.trusted_contributor_at.is_(None))
    ) or 0


# Users

@router.get("/admin/users", response_model=AdminUserListResponse)
async def search_users(
    q: str | None = Query(None, min_length=1, max_length=100),
    suspended: bool | None = Query(None),
    comped: bool | None = Query(None),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Find an account by the start of its username or email, or by exact id. No query = newest
    first, which makes the filters usable on their own ("show me everyone I've comped")."""
    where = []
    if q:
        # Prefix, not substring: lower(username)/lower(email) are indexed, and a leading
        # wildcard would throw that away and seq-scan the whole users table.
        prefix = f"{q.lower()}%"
        matches = [
            func.lower(User.username).like(prefix),
            func.lower(User.email).like(prefix),
        ]
        if q.isdigit():
            matches.append(User.id == int(q))
        where.append(or_(*matches))
    if suspended is not None:
        where.append(User.is_suspended.is_(suspended))
    if comped is not None:
        comp = User.subscription_status == SubscriptionStatus.COMPED
        where.append(comp if comped else ~comp)

    total = await db.scalar(select(func.count()).select_from(User).where(*where)) or 0
    rows = (await db.execute(
        select(User).where(*where).order_by(User.id.desc()).limit(limit).offset(offset)
    )).scalars().all()
    names = await moderation.usernames(
        db, {u.suspended_by_id for u in rows} | {u.comped_by_id for u in rows}
    )
    return AdminUserListResponse(
        items=[_user_row(u, names) for u in rows], total=total, limit=limit, offset=offset,
    )


@router.get("/admin/users/{user_id}", response_model=AdminUserResponse)
async def user_detail(
    user_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    return await _respond(await _get_user(user_id, db), db)


@router.post("/admin/users/{user_id}/suspend", response_model=AdminUserResponse)
async def suspend_user(
    user_id: int,
    body: SuspendRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Suspend an account for a fixed window (or permanently) and kill its sessions."""
    user = await _get_user(user_id, db)
    if user.id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't suspend yourself.")
    if user.role == UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Superusers can't be suspended.")
    if user.role != UserRole.USER and admin.role != UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a superuser can suspend staff.")

    until = moderation.apply_suspension(user, admin.id, body.duration, body.reason)
    moderation.log_action(
        db, admin.id, "user.suspend", "users", user.id,
        f"{body.duration}{f' - {body.reason}' if body.reason else ''}",
    )
    await db.commit()
    await end_all_sessions(db, user_id)  # kill sessions immediately
    await db.refresh(user)

    ends = "permanently" if until is None else f"until {until:%d %b %Y}"
    _notify(
        user.id, "Your account is suspended",
        f"Your account has been suspended {ends}."
        + (f" Reason: {body.reason}" if body.reason else ""),
        {"type": "account_suspended", "duration": body.duration},
    )
    return await _respond(user, db)


@router.post("/admin/users/{user_id}/unsuspend", response_model=AdminUserResponse)
async def unsuspend_user(
    user_id: int,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    user = await _get_user(user_id, db)
    if not user.is_suspended:
        raise HTTPException(status.HTTP_409_CONFLICT, "That account isn't suspended.")
    moderation.clear_suspension(user)
    moderation.log_action(db, admin.id, "user.unsuspend", "users", user.id)
    await db.commit()
    await db.refresh(user)
    _notify(
        user.id, "Your account is back",
        "Your suspension has been lifted. Welcome back.",
        {"type": "account_unsuspended"},
    )
    return await _respond(user, db)


@router.post("/admin/users/{user_id}/close", response_model=AdminUserResponse)
async def close_account(
    user_id: int,
    body: CloseAccountRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Close an account the way a user-requested deletion does: deactivate, stamp deleted_at
    (the purge job takes the PII after the grace window) and revoke every session."""
    user = await _get_user(user_id, db)
    if user.id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't close your own account here.")
    if user.role == UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Superusers can't be closed.")
    if user.role != UserRole.USER and admin.role != UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a superuser can close a staff account.")
    if user.deleted_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That account is already closed.")

    user.is_active = False
    user.deleted_at = datetime.now(timezone.utc)
    user.closed_by_id = admin.id
    user.closed_reason = body.reason
    moderation.log_action(db, admin.id, "user.close", "users", user.id, body.reason)
    await db.commit()
    await end_all_sessions(db, user_id)
    await remove_all_devices(db, user_id)      # no sessions, and no pushes to a closed account
    search_tasks.enqueue_user_sync(user_id)    # out of search now, as a self-deletion is
    await db.refresh(user)
    return await _respond(user, db)


@router.post("/admin/users/{user_id}/reopen", response_model=AdminUserResponse)
async def reopen_account(
    user_id: int,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Undo a close, while the grace window means there is still an account to restore."""
    user = await _get_user(user_id, db)
    if user.deleted_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That account isn't closed.")
    if user.closed_by_id is None:
        # Deleted by its owner: that's their decision, and its data is being erased (D10).
        raise HTTPException(status.HTTP_409_CONFLICT, "The owner deleted this account; it can't be restored.")
    user.is_active = True
    user.deleted_at = None
    user.closed_by_id = None
    user.closed_reason = None
    moderation.log_action(db, admin.id, "user.reopen", "users", user.id)
    await db.commit()
    search_tasks.enqueue_user_sync(user_id)
    await db.refresh(user)
    return await _respond(user, db)


@router.put("/admin/users/{user_id}/role", response_model=AdminUserResponse)
async def set_role(
    user_id: int,
    body: RoleChangeRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Promote or demote. Superuser-only: handing out moderation powers is not a moderator call."""
    if admin.role != UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a superuser can change roles.")
    user = await _get_user(user_id, db)
    if user.id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't change your own role.")
    user.role = body.role
    moderation.log_action(db, admin.id, "user.role", "users", user.id, body.role.value)
    await db.commit()
    await db.refresh(user)
    return await _respond(user, db)


def _generated_password() -> str:
    """16 characters from letters and digits, with at least one of each (the strength rule)."""
    import secrets
    import string

    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(16))
        if any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw):
            return pw


@router.post("/admin/users/{user_id}/password", response_model=AdminPasswordResetResponse,
             dependencies=[Depends(rate_limit(10, 300, "adminpw"))])
async def reset_user_password(
    user_id: int,
    body: AdminPasswordResetRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Set a new password on someone's account (one given, or generated), for support when they
    can't use the emailed reset. Superuser-only: whoever knows the password can sign in as them.
    Signs them out everywhere and emails them that it happened; the audit log records who did it."""
    if admin.role != UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a superuser can reset passwords.")
    user = await _get_user(user_id, db)
    if user.id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Change your own password from Settings.")
    if user.role == UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Superusers' passwords can't be reset here.")
    if user.deleted_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That account is closed.")

    password = body.password or _generated_password()
    user.hashed_password = await hash_password_async(password)
    moderation.log_action(
        db, admin.id, "user.password_reset", "users", user.id,
        "generated" if body.password is None else "chosen by staff",
    )
    await db.commit()
    await end_all_sessions(db, user.id)
    await remove_all_devices(db, user.id)
    await _safe_security_email(
        user.email, "Your password was reset",
        "A MusicRANT team member reset your password at your request and signed out all your "
        "devices. If you didn't ask for this, reply to this email.",
    )
    return AdminPasswordResetResponse(password=password)


# Reserved usernames

def _may_manage(admin: User, row: ReservedUsername) -> bool:
    """Whether [admin] may see this reservation's password and release it."""
    return admin.role == UserRole.SUPERUSER or row.reserved_by_id == admin.id


def _reserved_row(row: ReservedUsername, admin: User, names: dict[int, str]) -> ReservedUsernameResponse:
    mine = _may_manage(admin, row)
    return ReservedUsernameResponse(
        id=row.id, username=row.username,
        password=reserved_usernames.unseal(row.password_sealed) if mine else None,
        reserved_by_id=row.reserved_by_id, reserved_by_username=names.get(row.reserved_by_id),
        pending=row.claimed_by_id is not None, can_release=mine, created_at=row.created_at,
    )


@router.get("/admin/reserved-usernames", response_model=ReservedUsernameListResponse)
async def list_reserved_usernames(
    q: str | None = Query(None, min_length=1, max_length=50),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reserved and not claimed yet, newest first. Passwords only on the rows [admin] may see."""
    where = []
    if q:
        prefix = q.strip().removeprefix("@").lower()
        where.append(func.lower(ReservedUsername.username).startswith(prefix, autoescape=True))
    total = await db.scalar(select(func.count()).select_from(ReservedUsername).where(*where)) or 0
    rows = (await db.scalars(
        select(ReservedUsername).where(*where).order_by(ReservedUsername.id.desc())
        .limit(limit).offset(offset)
    )).all()
    names = await moderation.usernames(db, {r.reserved_by_id for r in rows})
    return ReservedUsernameListResponse(
        items=[_reserved_row(r, admin, names) for r in rows], total=total, limit=limit, offset=offset,
    )


@router.post("/admin/reserved-usernames", response_model=ReservedUsernameResponse,
             status_code=status.HTTP_201_CREATED)
async def reserve_username(
    body: ReserveUsernameRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Hold a free username. The generated password is what claims it at sign-up."""
    name = body.username
    if name.lower() in reserved_usernames.PROTECTED_USERNAMES and admin.role != UserRole.SUPERUSER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a superuser can reserve that username.")
    taken = HTTPException(status.HTTP_409_CONFLICT, "That username is already taken.")
    already = HTTPException(status.HTTP_409_CONFLICT, "That username is already reserved.")
    if await reserved_usernames.find(db, name) is not None:
        raise already
    if await _username_taken(db, name):
        raise taken
    row = ReservedUsername(
        username=name, password_sealed=reserved_usernames.seal(reserved_usernames.new_password()),
        reserved_by_id=admin.id,
    )
    db.add(row)
    try:
        await db.flush()
        moderation.log_action(db, admin.id, "username.reserve", "reserved_usernames", row.id, f"@{name}")
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise already
    await db.refresh(row)
    return _reserved_row(row, admin, {admin.id: admin.username})


@router.delete("/admin/reserved-usernames/{reservation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def release_username(
    reservation_id: int,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Stop holding it: anyone can take the name again."""
    row = await db.get(ReservedUsername, reservation_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That username isn't reserved any more.")
    if not _may_manage(admin, row):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only whoever reserved it, or a superuser, can release it.")
    moderation.log_action(db, admin.id, "username.release", "reserved_usernames", row.id, f"@{row.username}")
    await db.delete(row)
    await db.commit()


# Audit log

@router.get("/admin/audit", response_model=AdminActionListResponse)
async def audit_log(
    target_type: str | None = Query(None, max_length=50),
    target_id: int | None = Query(None, ge=1),
    admin_id: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Newest first. Filterable by target so a user's page can show its own history."""
    where = []
    if target_type:
        where.append(AdminAction.target_type == target_type)
    if target_id:
        where.append(AdminAction.target_id == target_id)
    if admin_id:
        where.append(AdminAction.admin_id == admin_id)

    total = await db.scalar(select(func.count()).select_from(AdminAction).where(*where)) or 0
    rows = (await db.execute(
        select(AdminAction).where(*where)
        .order_by(AdminAction.created_at.desc(), AdminAction.id.desc())
        .limit(limit).offset(offset)
    )).scalars().all()
    names = await moderation.usernames(db, {r.admin_id for r in rows})
    user_ids = {r.target_id for r in rows if r.target_type == "users"}
    targets = {
        uid: (username, display_name)
        for uid, username, display_name in (await db.execute(
            select(User.id, User.username, User.display_name).where(User.id.in_(user_ids))
        )).all()
    } if user_ids else {}
    return AdminActionListResponse(
        items=[
            AdminActionResponse(
                id=r.id, admin_id=r.admin_id, admin_username=names.get(r.admin_id),
                action=r.action, target_type=r.target_type, target_id=r.target_id,
                target_username=targets.get(r.target_id, (None, None))[0] if r.target_type == "users" else None,
                target_display_name=targets.get(r.target_id, (None, None))[1] if r.target_type == "users" else None,
                detail=r.detail, created_at=r.created_at,
            )
            for r in rows
        ],
        total=total, limit=limit, offset=offset,
    )
