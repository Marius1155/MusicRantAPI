import logging
from datetime import datetime, timedelta, timezone
from pydantic import BaseModel

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    _email_code,
    _get_user_by_email,
    _user_search_text,
    _username_taken,
    get_current_user,
    get_current_user_optional,
    require_pro,
)
from app.api.reviews import build_review_responses
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.core.redis import (
    clear_email_change,
    cooldown_remaining,
    get_email_change,
    claim_email_change_attempt,
    start_cooldown,
    store_email_change_code,
)
from app.integrations.email import send_security_alert_email
from app.services.account_deletion import delete_account_data
from app.services.sessions import end_all_sessions
from app.workers import account_tasks
from app.services.devices import (
    list_devices,
    remove_all_devices,
    revoke_device,
    update_fcm_token,
)
from app.core.security import (
    generate_verification_code,
    hash_verification_code,
    verify_password_async,
    verify_verification_code,
)
from dataclasses import asdict

from app.core.config import settings
from app.integrations import s3_media
from app.models.social import Review
from app.models.user import PinnedReview, User, SubscriptionTier, SubscriptionStatus, UserRole
from app.schemas.common import Colors12
from app.schemas.profile import (
    ChangeEmailRequest,
    ChangeUsernameRequest,
    CustomColorsRequest,
    DeleteAccountRequest,
    DeviceResponse,
    FavoriteCategory,
    FcmTokenRequest,
    PinReorderRequest,
    ProfilePostItem,
    ProfilePostsResponse,
    ProfileRepliesResponse,
    ProfileResponse,
    PublicProfileResponse,
    SetBirthdateRequest,
    SetFavoritesRequest,
    UpdateProfileRequest,
    ConfirmImageRequest,
    ImageUploadRequest,
    ImageUploadTicket,
    UpdateSettingsRequest,
    UserSettingsResponse,
    VerifyEmailChangeRequest,
)
from app.services import favorites as favorites_svc
from app.services import media_uploads, reserved_usernames
from app.services.profile_design import validate_design
from app.services.notifications import get_or_create_settings
from app.services.profile_colors import (
    COMPANION_FIELDS, build_custom_palette, effective_theme_colors,
)
from app.services.relationships import follows, is_blocked_either, is_muting
from app.utils.age import MIN_AGE, TOO_YOUNG, age_on
from app.utils.colors import COLOR_FIELDS
from app.workers import search_tasks

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/users", tags=["users"])


async def _require_password(user: User, supplied: str | None) -> None:
    """Re-authenticate sensitive ops; social-only accounts (no password) skip this."""
    if user.hashed_password:
        if not supplied or not await verify_password_async(supplied, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect.",
            )


# Profile read / update

@router.get("/me", response_model=ProfileResponse)
async def get_my_profile(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("/me", response_model=ProfileResponse)
async def update_my_profile(
    data: UpdateProfileRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Partial update; only fields present in the request are changed."""
    fields = data.model_dump(exclude_unset=True)
    if "display_name" in fields:
        current_user.display_name = data.display_name  # already normalized (None clears)
        current_user.search_text = _user_search_text(current_user)
    if "bio" in fields:
        current_user.bio = (data.bio or "").strip()
    if "pronouns" in fields:
        current_user.pronouns = (data.pronouns or "").strip()
    await db.commit()
    if "display_name" in fields:
        search_tasks.enqueue_user_sync(current_user.id)
    return current_user


@router.put(
    "/me/birthdate",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(10, 3600, "birthdate"))],
)
async def set_birthdate(
    data: SetBirthdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Set once, for accounts made without one (Google/Apple, or from before it was asked).

    Too young: nothing is stored, and an account made in the last day is deleted on the spot.
    An older one is left alone, since a mistyped year must not erase someone's reviews."""
    if current_user.date_of_birth is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Your date of birth is already set.")
    if age_on(data.date_of_birth) < MIN_AGE:
        if datetime.now(timezone.utc) - current_user.created_at < timedelta(days=1):
            await _delete_now(db, current_user)
        raise HTTPException(status.HTTP_403_FORBIDDEN, TOO_YOUNG)
    current_user.date_of_birth = data.date_of_birth
    await db.commit()


@router.patch("/me/username", response_model=ProfileResponse,
              dependencies=[Depends(rate_limit(10, 300, "username"))])
async def change_username(
    data: ChangeUsernameRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    claim = None
    if data.username.lower() != current_user.username.lower():
        claim = await reserved_usernames.check_claim(db, data.username, data.claim_password)
    if data.username.lower() != current_user.username.lower() and await _username_taken(
        db, data.username
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That username is already taken."
        )
    current_user.username = data.username
    current_user.search_text = _user_search_text(current_user)
    if claim is not None:
        await reserved_usernames.finish_claim(db, current_user, claim)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That username is already taken."
        )
    search_tasks.enqueue_user_sync(current_user.id)
    return current_user


# Email change (verify ownership of the NEW address via a code)

@router.post(
    "/me/email",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit(5, 3600, "emailchange"))],
)
async def request_email_change(
    data: ChangeEmailRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _require_password(current_user, data.current_password)
    if data.new_email == current_user.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="That is already your email."
        )
    if await _get_user_by_email(db, data.new_email) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That email is already in use."
        )
    if await cooldown_remaining("emailchange", str(current_user.id)) > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Please wait before requesting another code.",
        )

    code = generate_verification_code()
    await store_email_change_code(current_user.id, data.new_email, hash_verification_code(code))
    await start_cooldown("emailchange", str(current_user.id))
    # send to the new address; that proves they control it
    await _email_code(data.new_email, code)
    return {"message": "A verification code was sent to the new email address."}


@router.post("/me/email/verify", response_model=ProfileResponse,
             dependencies=[Depends(rate_limit(10, 300, "emailchangeverify"))])
async def verify_email_change(
    data: VerifyEmailChangeRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    bad_code = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired code."
    )
    pending = await get_email_change(current_user.id)
    if pending is None:
        raise bad_code
    new_email, code_hash, _ = pending
    attempt = await claim_email_change_attempt(current_user.id)
    if attempt < 0:
        raise bad_code
    if attempt > settings.EMAIL_CODE_MAX_ATTEMPTS:
        await clear_email_change(current_user.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many incorrect attempts. Request a new code.",
        )
    if not verify_verification_code(data.code, code_hash):
        raise bad_code

    # Re-check availability at commit time (someone could have taken it meanwhile).
    existing = await _get_user_by_email(db, new_email)
    if existing is not None and existing.id != current_user.id:
        await clear_email_change(current_user.id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That email is already in use."
        )

    await clear_email_change(current_user.id)
    old_email = current_user.email
    current_user.email = new_email
    current_user.is_verified = True
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That email is already in use."
        )
    # Tell the OLD address its email was changed (account-takeover tripwire).
    try:
        await send_security_alert_email(
            old_email, "Your email address was changed",
            f"The email on your MusicRant account was changed to {new_email}.",
        )
    except Exception:  # best-effort; never fail the change on a mail error
        pass
    return current_user


# Profile picture + banner (direct signed uploads to Cloudinary)

# profile/banner are the same flow at two different prefixes and roles.
_ROLES = {"profile": "avatar", "banner": "banner"}


def _prefix(kind: str, user_id: int) -> str:
    return (s3_media.avatar_prefix(user_id) if kind == "profile"
            else s3_media.banner_prefix(user_id))


async def _upload_url(kind: str, user: User, body: ImageUploadRequest) -> ImageUploadTicket:
    ticket = await media_uploads.presign(user.id, body.content_type, body.size)
    return ImageUploadTicket(**asdict(ticket))


def _color_prefix(kind: str) -> str:
    return "profile_picture_" if kind == "profile" else "banner_picture_"


async def _confirm_image(kind: str, user: User, token: str, db: AsyncSession) -> User:
    """Read the just-uploaded bytes back, generate the renditions, store URL + colors."""
    from app.utils.colors import COLOR_FIELDS

    field = "profile_picture" if kind == "profile" else "banner_picture"
    confirmed = await media_uploads.confirm(
        role=_ROLES[kind],
        prefix=_prefix(kind, user.id),
        user_id=user.id,
        token=token,
        current_url=getattr(user, field),
    )
    prefix = _color_prefix(kind)
    setattr(user, field, confirmed.url)
    for name in COLOR_FIELDS:
        setattr(user, f"{prefix}{name}", confirmed.colors[name])
    if kind == "profile":
        # give a premium user's custom-palette editor a sensible starting point (no-op once customized)
        from app.services.profile_colors import seed_custom_from_picture
        seed_custom_from_picture(user)
    await db.commit()
    return user


async def _delete_image(kind: str, user: User, db: AsyncSession) -> None:
    from app.utils.colors import COLOR_FIELDS

    await s3_media.delete_media(_prefix(kind, user.id))
    prefix = _color_prefix(kind)
    setattr(user, "profile_picture" if kind == "profile" else "banner_picture", None)
    for field in COLOR_FIELDS:
        setattr(user, f"{prefix}{field}", "")
    await db.commit()


@router.post(
    "/me/profile-picture/upload-url",
    response_model=ImageUploadTicket,
    dependencies=[Depends(rate_limit(20, 300, "uploadurl"))],
)
async def profile_picture_upload_url(
    body: ImageUploadRequest, current_user: User = Depends(get_current_user)
):
    return await _upload_url("profile", current_user, body)


@router.put("/me/profile-picture", response_model=ProfileResponse)
async def confirm_profile_picture(
    body: ConfirmImageRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    return await _confirm_image("profile", current_user, body.media_token, db)


@router.delete("/me/profile-picture", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile_picture(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await _delete_image("profile", current_user, db)


@router.post(
    "/me/banner/upload-url",
    response_model=ImageUploadTicket,
    dependencies=[Depends(rate_limit(20, 300, "uploadurl"))],
)
async def banner_upload_url(
    body: ImageUploadRequest, current_user: User = Depends(require_pro)
):
    """Banner is a DEAFENING feature."""
    return await _upload_url("banner", current_user, body)


@router.put("/me/banner", response_model=ProfileResponse)
async def confirm_banner(
    body: ConfirmImageRequest,
    current_user: User = Depends(require_pro), db: AsyncSession = Depends(get_db)
):
    return await _confirm_image("banner", current_user, body.media_token, db)


@router.delete("/me/banner", status_code=status.HTTP_204_NO_CONTENT)
async def delete_banner(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    # not require_pro: a lapsed user must still be able to remove their banner
    await _delete_image("banner", current_user, db)


# DEAFENING profile design (layout, background, borders, effects), and the images it uses

class ProfileDesignRequest(BaseModel):
    design: dict


class ProfileDesignResponse(BaseModel):
    design: dict | None = None


class DesignImageResponse(BaseModel):
    url: str


@router.put("/me/profile-design", response_model=ProfileDesignResponse,
            dependencies=[Depends(rate_limit(60, 300, "profiledesign"))])
async def save_profile_design(
    body: ProfileDesignRequest,
    current_user: User = Depends(require_pro), db: AsyncSession = Depends(get_db),
):
    current_user.profile_design = validate_design(body.design, current_user.id)
    await db.commit()
    return ProfileDesignResponse(design=current_user.profile_design)


@router.delete("/me/profile-design", status_code=status.HTTP_204_NO_CONTENT)
async def reset_profile_design(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    # not require_pro: anyone may go back to the standard profile
    current_user.profile_design = None
    await db.commit()


@router.post("/me/design-images/upload-url", response_model=ImageUploadTicket,
             dependencies=[Depends(rate_limit(30, 300, "designupload"))])
async def design_image_upload_url(
    body: ImageUploadRequest, current_user: User = Depends(require_pro),
):
    return await _upload_url("design", current_user, body)


@router.put("/me/design-images", response_model=DesignImageResponse)
async def confirm_design_image(
    body: ConfirmImageRequest,
    current_user: User = Depends(require_pro),
):
    """Moderated and stored like a banner (profiles are public); the URL goes in the design."""
    confirmed = await media_uploads.confirm(
        role="banner",
        prefix=s3_media.design_image_prefix(current_user.id, body.media_token),
        user_id=current_user.id,
        token=body.media_token,
        current_url=None,
    )
    return DesignImageResponse(url=confirmed.url)


# Account deletion (GDPR)

@router.delete(
    "/me",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit(5, 3600, "deleteaccount"))],
)
async def delete_account(
    data: DeleteAccountRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete the account and all its data now, no grace period (D10; see
    services/account_deletion). Needs the password, if the account has one, and the
    username typed out."""
    await _require_password(current_user, data.current_password)
    typed = (data.confirm_username or "").strip().lstrip("@").lower()
    if typed != current_user.username.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Type your username exactly to confirm.",
        )
    await _delete_now(db, current_user)
    return {"message": "Account deleted."}


async def _delete_now(db: AsyncSession, user: User) -> None:
    user_id = user.id
    # Unusable from this moment, whatever happens below.
    user.is_active = False
    user.deleted_at = datetime.now(timezone.utc)
    await db.commit()
    search_tasks.enqueue_user_sync(user_id)
    await end_all_sessions(db, user_id)
    await remove_all_devices(db, user_id)
    try:
        await delete_account_data(db, user_id)
    except Exception:
        # The account is already closed; the worker retries, and the sweep catches anything left.
        logger.exception("inline account deletion failed for %s; queued", user_id)
        await db.rollback()
        account_tasks.enqueue_account_deletion(user_id)


# Devices / sessions (multi-device + push tokens)

@router.get("/me/devices", response_model=list[DeviceResponse])
async def my_devices(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """List active sessions/devices (the client marks which one is itself)."""
    rows = await list_devices(db, current_user.id)
    return [
        DeviceResponse(
            id=d.id,
            device_id=d.device_id,
            platform=d.platform,
            device_name=d.device_name,
            has_push=bool(d.fcm_token),
            created_at=d.created_at,
            last_seen_at=d.last_seen_at,
        )
        for d in rows
    ]


@router.delete("/me/devices/{device_pk}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_my_device(
    device_pk: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Sign out one specific device/session (revokes its refresh token)."""
    if not await revoke_device(db, current_user.id, device_pk):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found.")


@router.put("/me/fcm-token", status_code=status.HTTP_204_NO_CONTENT)
async def update_my_fcm_token(
    data: FcmTokenRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Refresh a device's push token without re-login (FCM tokens rotate)."""
    if not await update_fcm_token(db, current_user.id, data.device_id, data.fcm_token):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No matching device for this account.",
        )


# Custom palette (DEAFENING)

@router.put("/me/colors", response_model=ProfileResponse)
async def set_custom_colors(
    data: CustomColorsRequest,
    current_user: User = Depends(require_pro),
    db: AsyncSession = Depends(get_db),
):
    """Set the DEAFENING custom palette: the 4 backgrounds drive auto-derived text/star
    companions (kept as recommendations) unless an override is supplied."""
    for field, value in build_custom_palette(data.backgrounds(), data.overrides()).items():
        setattr(current_user, field, value)
    await db.commit()
    return current_user


@router.delete("/me/colors", response_model=ProfileResponse)
async def clear_custom_colors(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Revert to the app palette (also lets a lapsed user clear a stale custom palette)."""
    for field in COLOR_FIELDS:
        setattr(current_user, f"custom_{field}", "")
    for comp in COMPANION_FIELDS:
        setattr(current_user, f"recommended_{comp}", "")
    await db.commit()
    return current_user


# Settings

@router.get("/me/settings", response_model=UserSettingsResponse)
async def get_my_settings(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    prefs = await get_or_create_settings(db, current_user.id)
    await db.commit()
    return prefs


@router.patch("/me/settings", response_model=UserSettingsResponse)
async def update_my_settings(
    data: UpdateSettingsRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    prefs = await get_or_create_settings(db, current_user.id)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(prefs, field, value)
    await db.commit()
    return prefs


# Pinned posts

@router.put("/me/pinned/{review_id}", status_code=status.HTTP_204_NO_CONTENT)
async def pin_review(
    review_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    review = await db.get(Review, review_id)
    if review is None or review.is_deleted or review.user_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Post not found.")
    if review.parent_id is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can only pin a top-level post or review.")
    existing = await db.scalar(
        select(PinnedReview).where(
            PinnedReview.user_id == current_user.id, PinnedReview.review_id == review_id
        )
    )
    if existing is not None:
        return  # idempotent
    count = await db.scalar(
        select(func.count()).select_from(PinnedReview).where(PinnedReview.user_id == current_user.id)
    )
    if count >= settings.PINNED_REVIEWS_CAP:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"You can pin at most {settings.PINNED_REVIEWS_CAP} posts."
        )
    # new pins go to the top of the list (lowest position)
    min_pos = await db.scalar(
        select(func.min(PinnedReview.position)).where(PinnedReview.user_id == current_user.id)
    )
    new_pos = (min_pos - 1) if min_pos is not None else 0
    db.add(PinnedReview(user_id=current_user.id, review_id=review_id, position=new_pos))
    await db.commit()


@router.delete("/me/pinned/{review_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unpin_review(
    review_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await db.execute(
        delete(PinnedReview).where(
            PinnedReview.user_id == current_user.id, PinnedReview.review_id == review_id
        )
    )
    await db.commit()


@router.put("/me/pinned", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_pinned(
    data: PinReorderRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Rewrite pin positions to match the given order (ids not currently pinned are ignored)."""
    rows = {
        p.review_id: p for p in (await db.execute(
            select(PinnedReview).where(PinnedReview.user_id == current_user.id)
        )).scalars().all()
    }
    for i, rid in enumerate(data.review_ids):
        if rid in rows:
            rows[rid].position = i
    await db.commit()


# Profile favourites

@router.put("/me/favorites/{content_type}", response_model=FavoriteCategory)
async def set_my_favorites(
    content_type: str,
    data: SetFavoritesRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Replace one favourites category (artists, projects, songs, music_videos,
    performance_videos, covers, events) with the given ids, in rank order."""
    return await favorites_svc.set_favorites(db, current_user.id, content_type, data.object_ids)


# Public profile + a user's posts/replies

def _colors12(user: User, prefix: str) -> Colors12:
    return Colors12(**{field: getattr(user, f"{prefix}{field}") for field in COLOR_FIELDS})


async def _pinned_responses(db: AsyncSession, user_id: int, viewer: User | None) -> list:
    rows = (await db.execute(
        select(PinnedReview).where(PinnedReview.user_id == user_id).order_by(PinnedReview.position)
    )).scalars().all()
    if not rows:
        return []
    found = {
        r.id: r for r in (await db.execute(
            select(Review).where(Review.id.in_([p.review_id for p in rows]), Review.is_deleted.is_(False))
        )).scalars()
    }
    return await build_review_responses(db, [found[p.review_id] for p in rows if p.review_id in found], viewer)


async def _public_profile(db: AsyncSession, user: User, viewer: User | None) -> PublicProfileResponse:
    is_self = viewer is not None and viewer.id == user.id
    other = viewer is not None and not is_self
    # top-level original posts (excludes reviews, reposts, replies, tombstones)
    posts_count = await db.scalar(
        select(func.count()).select_from(Review).where(
            Review.user_id == user.id,
            Review.parent_id.is_(None),
            Review.repost_of_id.is_(None),
            Review.content_type.is_(None),
            Review.is_deleted.is_(False),
        )
    ) or 0
    return PublicProfileResponse(
        id=user.id, username=user.username, display_name=user.display_name,
        bio=user.bio, pronouns=user.pronouns,
        profile_picture=user.profile_picture, banner_picture=user.banner_picture,
        subscription_tier=user.subscription_tier.value, subscription_tier_since=user.subscription_tier_since,
        is_founder=user.is_founder,
        colors=Colors12(**effective_theme_colors(user)),
        banner_colors=_colors12(user, "banner_picture_"),
        followers_count=user.followers_count, following_count=user.following_count,
        reviews_count=user.reviews_count, posts_count=posts_count,
        is_self=is_self,
        is_following=other and await follows(db, viewer.id, user.id),
        follows_you=other and await follows(db, user.id, viewer.id),
        is_muted=other and await is_muting(db, viewer.id, user.id),
        pinned=await _pinned_responses(db, user.id, viewer),
        design=user.profile_design if user.subscription_tier == SubscriptionTier.PRO else None,
        favorites=await favorites_svc.favorites_for(db, user.id),
    )


async def _visible_profile_user(db: AsyncSession, user: User | None, viewer: User | None) -> User:
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    if viewer is not None and await is_blocked_either(db, viewer.id, user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    return user


@router.get("/username/{username}", response_model=PublicProfileResponse)
async def get_profile_by_username(
    username: str,
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    user = await db.scalar(select(User).where(func.lower(User.username) == username.lower()))
    user = await _visible_profile_user(db, user, viewer)
    return await _public_profile(db, user, viewer)


@router.get("/{user_id}", response_model=PublicProfileResponse)
async def get_profile(
    user_id: int,
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    user = await _visible_profile_user(db, await db.get(User, user_id), viewer)
    return await _public_profile(db, user, viewer)


@router.get("/{user_id}/posts", response_model=ProfilePostsResponse)
async def user_posts(
    user_id: int,
    cursor: int | None = Query(None, ge=1, description="id of the last item; omit to start"),
    limit: int = Query(20, ge=1, le=50),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """A user's top-level posts/reviews/reposts (newest first), each with their own first
    follow-up reply on it if there is one."""
    await _visible_profile_user(db, await db.get(User, user_id), viewer)
    stmt = (
        select(Review)
        .where(Review.user_id == user_id, Review.parent_id.is_(None), Review.is_deleted.is_(False),
               Review.is_latest.is_(True))
        .order_by(Review.id.desc()).limit(limit)
    )
    if cursor is not None:
        stmt = stmt.where(Review.id < cursor)
    rows = (await db.execute(stmt)).scalars().all()

    self_replies: dict[int, Review] = {}
    if rows:
        for sr in (await db.execute(
            select(Review).where(
                Review.parent_id.in_([r.id for r in rows]),
                Review.user_id == user_id, Review.is_deleted.is_(False),
            ).order_by(Review.parent_id, Review.id)
        )).scalars().all():
            self_replies.setdefault(sr.parent_id, sr)  # earliest self-reply per post

    # Posts and their self-replies are built together, then paired back up.
    wanted = list(rows) + [self_replies[r.id] for r in rows if r.id in self_replies]
    built = {resp.id: resp for resp in await build_review_responses(db, wanted, viewer)}
    items = [
        ProfilePostItem(
            post=built[r.id],
            self_reply=built[self_replies[r.id].id] if r.id in self_replies else None,
        )
        for r in rows
    ]
    next_cursor = rows[-1].id if len(rows) == limit else None
    return ProfilePostsResponse(items=items, next_cursor=next_cursor)


@router.get("/{user_id}/replies", response_model=ProfileRepliesResponse)
async def user_replies(
    user_id: int,
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(20, ge=1, le=50),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """A user's replies (newest first); each carries its parent embedded for context."""
    await _visible_profile_user(db, await db.get(User, user_id), viewer)
    stmt = (
        select(Review)
        .where(Review.user_id == user_id, Review.parent_id.isnot(None), Review.is_deleted.is_(False))
        .order_by(Review.id.desc()).limit(limit)
    )
    if cursor is not None:
        stmt = stmt.where(Review.id < cursor)
    rows = (await db.execute(stmt)).scalars().all()
    items = await build_review_responses(db, list(rows), viewer)
    next_cursor = rows[-1].id if len(rows) == limit else None
    return ProfileRepliesResponse(items=items, next_cursor=next_cursor)


class DevTierRequest(BaseModel):
    tier: SubscriptionTier  # "free" | "basic" | "pro"


@router.post("/me/dev-tier", response_model=ProfileResponse)
async def dev_set_tier(
        data: DevTierRequest,
        current_user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
):
    """Testing-only: switch your own tier. Open to staff (who can already comp anyone,
    themselves included, from the admin tools), or to everyone when ALLOW_SELF_TIER_SWITCH is on."""
    is_staff = current_user.role in (UserRole.ADMIN, UserRole.SUPERUSER)
    if not (settings.ALLOW_SELF_TIER_SWITCH or is_staff):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    current_user.subscription_tier = data.tier
    current_user.subscription_status = (
        SubscriptionStatus.NONE if data.tier == SubscriptionTier.FREE else SubscriptionStatus.COMPED
    )
    current_user.subscription_expires_at = None
    # Back to free also ends any comp, so the admin tools stop listing it as comped.
    if data.tier == SubscriptionTier.FREE:
        current_user.comped_by_id = None
        current_user.comped_at = None
        current_user.comp_reason = None
    await db.commit()
    return current_user