import logging
import re
import secrets

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import (
    clear_password_reset_code,
    clear_verification_code,
    cooldown_remaining,
    get_password_reset_code,
    get_verification_code,
    increment_password_reset_attempts,
    increment_verification_attempts,
    is_refresh_token_valid,
    revoke_all_refresh_tokens,
    revoke_refresh_token,
    start_cooldown,
    store_password_reset_code,
    store_refresh_token,
    store_verification_code,
)
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_verification_code,
    hash_password,
    hash_verification_code,
    verify_password,
    verify_verification_code,
)
from app.core.ratelimit import (
    clear_login_failures,
    login_lock_remaining,
    rate_limit,
    register_login_failure,
)
from app.integrations.email import (
    EmailSendError,
    send_security_alert_email,
    send_verification_email,
)
from app.integrations.social_auth import (
    SocialAuthError,
    SocialIdentity,
    verify_apple_token,
    verify_google_token,
)
from app.services.devices import (
    register_device,
    remove_all_devices,
    remove_device_by_jti,
    rotate_device,
)
from app.models.mixins import build_search_text
from app.models.user import SubscriptionTier, User, UserRole
from app.schemas.auth import (
    USERNAME_MAX,
    USERNAME_MIN,
    AvailabilityResponse,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    ResendCodeRequest,
    ResetPasswordRequest,
    SetPasswordRequest,
    SignupPendingResponse,
    SignupRequest,
    SocialAuthRequest,
    TokenResponse,
    UserResponse,
    VerifyEmailRequest,
)
from app.schemas.auth import (
    _normalize_username as normalize_username,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])
_bearer = HTTPBearer()
_bearer_optional = HTTPBearer(auto_error=False)


# Dependencies

async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(credentials.credentials)
        if payload.get("type") != "access":
            raise exc
        user_id = int(payload["sub"])
    except jwt.PyJWTError:
        raise exc

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise exc
    if user.is_suspended:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Your account is suspended."
        )
    return user


async def get_current_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_optional),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Like get_current_user but returns None instead of 401 when no/invalid token is sent.
    For public endpoints (profiles, browsing) that personalize when a viewer is logged in."""
    if credentials is None:
        return None
    try:
        payload = decode_token(credentials.credentials)
        if payload.get("type") != "access":
            return None
        user = await db.get(User, int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    if user is None or not user.is_active or user.is_suspended:
        return None
    return user


def require_premium(current_user: User = Depends(get_current_user)) -> User:
    """Gate a route to paying subscribers (basic or pro)."""
    if current_user.subscription_tier == SubscriptionTier.FREE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This feature requires a subscription.",
        )
    return current_user


def require_pro(current_user: User = Depends(get_current_user)) -> User:
    """Gate a route to DEAFENING (pro) subscribers only (e.g. custom colors)."""
    if current_user.subscription_tier != SubscriptionTier.PRO:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This feature requires DEAFENING.",
        )
    return current_user


def require_staff(current_user: User = Depends(get_current_user)) -> User:
    """Gate a route to admins and superusers (e.g. content moderation)."""
    if current_user.role not in (UserRole.ADMIN, UserRole.SUPERUSER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required."
        )
    return current_user


# Helpers

async def _issue_tokens(user_id: int, db: AsyncSession, device=None, is_new_user: bool = False) -> TokenResponse:
    access_token = create_access_token(user_id)
    refresh_token, jti = create_refresh_token(user_id)
    await store_refresh_token(jti, user_id)
    await register_device(db, user_id, jti, device)  # track the session/device
    return TokenResponse(access_token=access_token, refresh_token=refresh_token, is_new_user=is_new_user)


async def _safe_security_email(email: str, title: str, detail: str) -> None:
    """Security alerts are best-effort; never fail the operation if mail bounces."""
    try:
        await send_security_alert_email(email, title, detail)
    except EmailSendError:
        logger.warning("Failed to send security alert (%s) to %s", title, email)


def _user_search_text(user: User) -> str:
    return build_search_text(user.username, user.display_name)


async def _username_taken(db: AsyncSession, username: str) -> bool:
    result = await db.execute(
        select(User.id).where(func.lower(User.username) == username.lower())
    )
    return result.scalar_one_or_none() is not None


async def _get_user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(User.email == email.lower()))
    return result.scalar_one_or_none()


async def _email_code(email: str, code: str) -> None:
    try:
        await send_verification_email(email, code)
    except EmailSendError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not send the email. Please try again.",
        )


async def _send_code(email: str) -> None:
    """Generate, store (hashed), and email a fresh signup verification code."""
    code = generate_verification_code()
    await store_verification_code(email, hash_verification_code(code))
    await _email_code(email, code)


def _auto_username_base(identity: SocialIdentity) -> str:
    raw = ""
    if identity.email:
        raw = identity.email.split("@", 1)[0]
    if not raw and identity.name:
        raw = identity.name
    raw = re.sub(r"[^A-Za-z0-9_.]", "", raw)[: USERNAME_MAX - 4]
    if len(raw) < USERNAME_MIN:
        raw = f"{raw}user"
    return raw[:USERNAME_MAX] or "user"


async def _unique_username(db: AsyncSession, base: str) -> str:
    if not await _username_taken(db, base):
        return base
    for _ in range(20):
        candidate = f"{base}{secrets.randbelow(10000):04d}"[:USERNAME_MAX]
        if not await _username_taken(db, candidate):
            return candidate
    return f"user{secrets.randbelow(10_000_000):07d}"


# Email signup + verification

@router.post(
    "/signup",
    response_model=SignupPendingResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(5, 60, "signup"))],
)
async def signup(data: SignupRequest, db: AsyncSession = Depends(get_db)):
    """Create an unverified account and email a code. No tokens until verify-email."""
    existing = await _get_user_by_email(db, data.email)
    if existing is not None:
        if existing.is_verified:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )
        # unverified account exists: let them resume signup with new details
        if existing.username.lower() != data.username.lower() and await _username_taken(
            db, data.username
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That username is already taken.",
            )
        existing.username = data.username
        existing.display_name = data.display_name
        existing.hashed_password = hash_password(data.password)
        existing.search_text = _user_search_text(existing)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That username is already taken.",
            )
        await _send_code(data.email)
        return SignupPendingResponse(
            message="Account already pending verification; a new code was sent.",
            email=data.email,
        )

    if await _username_taken(db, data.username):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That username is already taken.",
        )

    user = User(
        email=data.email,
        username=data.username,
        display_name=data.display_name,
        hashed_password=hash_password(data.password),
        is_verified=False,
    )
    user.search_text = _user_search_text(user)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # Lost a race on email or username uniqueness.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email or username already taken.",
        )

    await _send_code(data.email)
    return SignupPendingResponse(
        message="Account created. Check your email for a verification code.",
        email=data.email,
    )


@router.post(
    "/verify-email",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit(10, 60, "verifyemail"))],
)
async def verify_email(data: VerifyEmailRequest, db: AsyncSession = Depends(get_db)):
    """Confirm the emailed code and, on success, log the user in."""
    bad_code = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid or expired verification code.",
    )

    user = await _get_user_by_email(db, data.email)
    if user is None:
        raise bad_code
    if user.is_verified:
        # Already verified: never hand back tokens without a credential (that would let
        # anyone who knows an email log in). Send them to the normal login flow.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This email is already verified. Please log in.",
        )

    stored = await get_verification_code(data.email)
    if stored is None:
        raise bad_code
    code_hash, attempts = stored
    if attempts >= settings.EMAIL_CODE_MAX_ATTEMPTS:
        await clear_verification_code(data.email)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many incorrect attempts. Request a new code.",
        )

    if not verify_verification_code(data.code, code_hash):
        await increment_verification_attempts(data.email)
        raise bad_code

    await clear_verification_code(data.email)
    user.is_verified = True
    await db.commit()
    return await _issue_tokens(user.id, db, data.device)


@router.post(
    "/resend-code",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit(5, 300, "resend"))],
)
async def resend_code(data: ResendCodeRequest, db: AsyncSession = Depends(get_db)):
    """Send a fresh verification code (rate-limited by a per-email cooldown)."""
    remaining = await cooldown_remaining("emailverify", data.email)
    if remaining > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Please wait {remaining}s before requesting another code.",
        )

    user = await _get_user_by_email(db, data.email)
    # Don't reveal whether the email exists; only actually send for unverified users.
    if user is not None and not user.is_verified:
        await start_cooldown("emailverify", data.email)
        await _send_code(data.email)
    return {"message": "If that account needs verification, a new code was sent."}


# Social sign-in (Google / Apple)

@router.post(
    "/google",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit(10, 60, "social"))],
)
async def google_auth(data: SocialAuthRequest, db: AsyncSession = Depends(get_db)):
    try:
        identity = await verify_google_token(data.id_token)
    except SocialAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    return await _social_login(db, identity, data)


@router.post(
    "/apple",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit(10, 60, "social"))],
)
async def apple_auth(data: SocialAuthRequest, db: AsyncSession = Depends(get_db)):
    try:
        identity = await verify_apple_token(data.id_token)
    except SocialAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    return await _social_login(db, identity, data)


async def _social_login(
    db: AsyncSession, identity: SocialIdentity, data: SocialAuthRequest
) -> TokenResponse:
    """Find-or-link-or-create an account from a verified social identity."""
    sub_column = User.google_sub if identity.provider == "google" else User.apple_sub

    # 1) returning user: match by the provider's stable sub
    result = await db.execute(select(User).where(sub_column == identity.sub))
    user = result.scalar_one_or_none()

    # 2) same email exists: link this provider to it
    if user is None and identity.email:
        user = await _get_user_by_email(db, identity.email)
        if user is not None:
            setattr(user, f"{identity.provider}_sub", identity.sub)
            if identity.email_verified and not user.is_verified:
                user.is_verified = True
            await db.commit()

    # 3) Brand-new account.
    created = False
    if user is None:
        if not identity.email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No email available from the provider; sign up with email instead.",
            )
        base = data.username or _auto_username_base(identity)
        username = await _unique_username(db, base)
        user = User(
            email=identity.email,
            username=username,
            display_name=data.display_name or identity.name,
            hashed_password=None,  # social-only until the user sets a password
            is_verified=identity.email_verified,
        )
        setattr(user, f"{identity.provider}_sub", identity.sub)
        user.search_text = _user_search_text(user)
        db.add(user)
        try:
            await db.commit()
            created = True
        except IntegrityError:
            await db.rollback()
            # Race: the email/username got taken between our check and commit.
            existing = await _get_user_by_email(db, identity.email)
            if existing is None:
                raise
            setattr(existing, f"{identity.provider}_sub", identity.sub)
            await db.commit()
            user = existing

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Account disabled"
        )
    return await _issue_tokens(user.id, db, data.device, is_new_user=created)


# Password reset (logged out) + change (logged in)

@router.post(
    "/forgot-password",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit(5, 300, "forgot"))],
)
async def forgot_password(data: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Email a reset code. Always 202 so it never reveals whether the email exists."""
    remaining = await cooldown_remaining("pwreset", data.email)
    if remaining == 0:
        user = await _get_user_by_email(db, data.email)
        # Only send to a real, verified, password-capable account.
        if user is not None and user.is_verified and user.hashed_password:
            code = generate_verification_code()
            await store_password_reset_code(data.email, hash_verification_code(code))
            await start_cooldown("pwreset", data.email)
            await _email_code(data.email, code)
    return {"message": "If an account exists for that email, a reset code was sent."}


@router.post(
    "/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(10, 300, "reset"))],
)
async def reset_password(data: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Verify the emailed code and set a new password, logging out all sessions."""
    bad_code = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid or expired reset code.",
    )
    stored = await get_password_reset_code(data.email)
    if stored is None:
        raise bad_code
    code_hash, attempts = stored
    if attempts >= settings.EMAIL_CODE_MAX_ATTEMPTS:
        await clear_password_reset_code(data.email)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many incorrect attempts. Request a new code.",
        )
    if not verify_verification_code(data.code, code_hash):
        await increment_password_reset_attempts(data.email)
        raise bad_code

    user = await _get_user_by_email(db, data.email)
    if user is None:
        raise bad_code
    await clear_password_reset_code(data.email)
    user.hashed_password = hash_password(data.password)
    await db.commit()
    # Stolen-password defence: invalidate every existing session + device.
    await revoke_all_refresh_tokens(user.id)
    await remove_all_devices(db, user.id)
    await _safe_security_email(
        user.email, "Your password was reset",
        "Your MusicRant password was just reset and all devices were signed out.",
    )


@router.post(
    "/change-password",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit(10, 300, "changepw"))],
)
async def change_password(
    data: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change password while logged in. Revokes other sessions, returns fresh tokens."""
    if current_user.hashed_password:
        if not verify_password(data.current_password, current_user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect.",
            )
    # (social-only accounts have no current password; use /auth/set-password)
    current_user.hashed_password = hash_password(data.password)
    await db.commit()
    # Sign out every other session, then re-register this device with fresh tokens.
    await revoke_all_refresh_tokens(current_user.id)
    await remove_all_devices(db, current_user.id)
    await _safe_security_email(
        current_user.email, "Your password was changed",
        "Your MusicRant password was just changed and other devices were signed out.",
    )
    return await _issue_tokens(current_user.id, db, data.device)


# Availability checks (signup/profile UX)

@router.get(
    "/check-username",
    response_model=AvailabilityResponse,
    dependencies=[Depends(rate_limit(30, 60, "checkuser"))],
)
async def check_username(username: str, db: AsyncSession = Depends(get_db)):
    try:
        username = normalize_username(username)
    except ValueError:
        return AvailabilityResponse(available=False)
    return AvailabilityResponse(available=not await _username_taken(db, username))


@router.get(
    "/check-email",
    response_model=AvailabilityResponse,
    dependencies=[Depends(rate_limit(30, 60, "checkemail"))],
)
async def check_email(email: str, db: AsyncSession = Depends(get_db)):
    return AvailabilityResponse(available=await _get_user_by_email(db, email) is None)


# Login / token lifecycle

@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(rate_limit(10, 60, "login"))],
)
async def login(data: LoginRequest, db: AsyncSession = Depends(get_db)):
    """Log in with either email or username + password (brute-force locked)."""
    identifier = data.identifier.strip()

    locked = await login_lock_remaining(identifier)
    if locked > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(locked)},
        )

    if "@" in identifier:
        query = select(User).where(User.email == identifier.lower())
    else:
        query = select(User).where(func.lower(User.username) == identifier.lower())
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    # Constant-ish behaviour: a social-only account has no password to verify.
    if not user or not user.hashed_password or not verify_password(
        data.password, user.hashed_password
    ):
        await register_login_failure(identifier)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Account disabled"
        )
    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email not verified. Check your inbox for a code.",
        )

    await clear_login_failures(identifier)
    return await _issue_tokens(user.id, db, data.device)


@router.post(
    "/set-password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(10, 300, "setpw"))],
)
async def set_password(
    data: SetPasswordRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Add an email+password login, e.g. for a Google/Apple account."""
    current_user.hashed_password = hash_password(data.password)
    await db.commit()


@router.post(
    "/refresh",
    response_model=TokenResponse,
    # Stays IP-keyed (the refresh token is in the body, so client_key can't see a user),
    # so the cap has to clear carrier NAT where thousands of clients share one address.
    dependencies=[Depends(rate_limit(300, 60, "refresh"))],
)
async def refresh(data: RefreshRequest, db: AsyncSession = Depends(get_db)):
    exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token"
    )
    try:
        payload = decode_token(data.refresh_token)
        if payload.get("type") != "refresh":
            raise exc
        jti = payload["jti"]
        user_id = int(payload["sub"])
    except jwt.PyJWTError:
        raise exc

    if not await is_refresh_token_valid(jti):
        raise exc

    # Rotate: revoke old jti, mint a new pair, and move the device's session onto it.
    await revoke_refresh_token(jti)
    access_token = create_access_token(user_id)
    new_refresh, new_jti = create_refresh_token(user_id)
    await store_refresh_token(new_jti, user_id)
    await rotate_device(db, jti, new_jti, data.device)
    return TokenResponse(access_token=access_token, refresh_token=new_refresh)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(data: LogoutRequest, db: AsyncSession = Depends(get_db)):
    try:
        payload = decode_token(data.refresh_token)
        if payload.get("type") == "refresh":
            await revoke_refresh_token(payload["jti"])
            await remove_device_by_jti(db, payload["jti"])
    except jwt.PyJWTError:
        pass


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Revoke every refresh token + device for the user (sign out everywhere)."""
    await revoke_all_refresh_tokens(current_user.id)
    await remove_all_devices(db, current_user.id)


@router.get("/me", response_model=UserResponse)
async def me(current_user: User = Depends(get_current_user)):
    return current_user
