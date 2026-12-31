import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import (
    claim_code_send,
    clear_password_reset_code,
    clear_verification_code,
    cooldown_remaining,
    get_password_reset_code,
    get_verification_code,
    claim_password_reset_attempt,
    claim_verification_attempt,
    is_email_suppressed,
    record_outbound_email,
    suppress_email,
    start_cooldown,
    store_password_reset_code,
    store_verification_code,
)
from app.core.refresh_tokens import (
    REFRESH_PENDING,
    claim_refresh_token,
    publish_refresh_result,
    read_refresh_result,
    release_refresh_claim,
    revoke_refresh_family,
    revoke_refresh_token,
    store_refresh_token,
)
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_verification_code,
    hash_password_async,
    hash_verification_code,
    password_needs_rehash,
    verify_password_async,
    verify_verification_code,
)
from app.core.ratelimit import (
    clear_login_failures,
    client_ip,
    login_ip_lock_remaining,
    login_needs_captcha,
    rate_limit,
    register_login_failure,
)
from app.integrations.email import (
    EmailSendError,
    send_security_alert_email,
    send_verification_email,
)
from app.integrations import apple_signin
from app.integrations.hcaptcha import CaptchaError, captcha_enabled, verify_captcha
from app.integrations.social_auth import (
    SocialAuthError,
    SocialIdentity,
    check_nonce,
    verify_apple_token,
    verify_google_token,
)
from app.workers import search_tasks
from app.services.sessions import access_token_revoked, end_all_sessions, end_session
from app.services.devices import (
    register_device,
    remove_all_devices,
    remove_device_by_jti,
    rotate_device,
)
from app.models.mixins import build_search_text
from app.models.user import SubscriptionTier, User, UserRole
from app.services import moderation, reserved_usernames
from app.utils.age import MIN_AGE, TOO_YOUNG, age_on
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
    UsernameAvailabilityResponse,
    VerifyEmailRequest,
)
from app.schemas.auth import (
    _normalize_username as normalize_username,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

_DISPOSABLE_DOMAINS = frozenset(
    d.strip().lower() for d in settings.DISPOSABLE_EMAIL_DOMAINS.split(",") if d.strip()
)

router = APIRouter(prefix="/auth", tags=["auth"])
_bearer = HTTPBearer()
_bearer_optional = HTTPBearer(auto_error=False)


# Dependencies

def _suspension_message(user: User) -> str:
    """Tell a suspended user when they get back in, so support doesn't have to."""
    if user.suspended_until is None:
        return "Your account is suspended."
    return f"Your account is suspended until {user.suspended_until:%d %b %Y, %H:%M} UTC."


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
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        raise exc

    user = await db.get(User, user_id)
    if user is None or not user.is_active or access_token_revoked(user, payload):
        raise exc
    if user.is_suspended:
        # A timed suspension ends on its own; the first request after it expires clears the flag.
        if moderation.suspension_expired(user):
            moderation.clear_suspension(user)
            await db.commit()
        else:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_suspension_message(user),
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
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None
    if user is None or not user.is_active or access_token_revoked(user, payload):
        return None
    if user.is_suspended:
        if not moderation.suspension_expired(user):
            return None
        moderation.clear_suspension(user)
        await db.commit()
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


def require_premium_or_staff(current_user: User = Depends(get_current_user)) -> User:
    """Contributor routes that staff also need. An admin replacing a rejected cover shouldn't
    have to hold a subscription to do their job."""
    if current_user.role in (UserRole.ADMIN, UserRole.SUPERUSER):
        return current_user
    return require_premium(current_user)


def require_staff(current_user: User = Depends(get_current_user)) -> User:
    """Gate a route to admins and superusers (e.g. content moderation)."""
    if current_user.role not in (UserRole.ADMIN, UserRole.SUPERUSER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required."
        )
    return current_user


# Helpers

async def _issue_tokens(user_id: int, db: AsyncSession, device=None, is_new_user: bool = False) -> TokenResponse:
    refresh_token, jti = create_refresh_token(user_id)
    access_token = create_access_token(user_id, family=jti)  # a new sign-in's family is its first jti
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
    if await is_email_suppressed(email):
        return  # hard-bounced before; sending again only damages our sender reputation
    try:
        await send_verification_email(email, code)
    except EmailSendError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not send the email. Please try again.",
        )
    sent = await record_outbound_email()
    if sent == settings.EMAIL_HOURLY_ALERT_THRESHOLD:  # == so it fires once per hour, not per send
        logger.warning(
            "outbound verification emails passed %s in one hour - possible signup abuse", sent
        )


async def _may_send_code(scope: str, email: str) -> bool:
    """Cooldown plus a per-address 24h cap.

    Bounds how much mail a single address can be sent without ever refusing a code to
    someone who legitimately needs one (a real user never approaches the cap).
    """
    if await cooldown_remaining(scope, email) > 0:
        return False
    return await claim_code_send(scope, email, settings.EMAIL_CODE_MAX_PER_DAY)


async def _send_code(email: str) -> None:
    """Generate, store (hashed), and email a fresh signup verification code."""
    if not await _may_send_code("emailverify", email):
        return
    code = generate_verification_code()
    await store_verification_code(email, hash_verification_code(code))
    await start_cooldown("emailverify", email)
    await _email_code(email, code)


def _is_disposable(email: str) -> bool:
    return email.rsplit("@", 1)[-1].strip().lower() in _DISPOSABLE_DOMAINS


def _resend_signature_ok(msg_id: str, timestamp: str, body: bytes, header: str) -> bool:
    """Verify a Svix-signed Resend webhook (signature over id.timestamp.body)."""
    secret = settings.RESEND_WEBHOOK_SECRET
    if not (secret and msg_id and timestamp and header):
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:  # reject replays of an old delivery
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except (ValueError, TypeError, base64.binascii.Error):
        return False
    signed = b".".join([msg_id.encode(), timestamp.encode(), body])
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    # Header holds space-separated "v1,<sig>" pairs; more than one during secret rotation.
    return any(
        version == "v1" and hmac.compare_digest(sig, expected)
        for version, _, sig in (part.partition(",") for part in header.split())
    )


_HARD_BOUNCE_TYPES = {"permanent", "hard"}


def _addresses_to_suppress(payload: dict) -> tuple[list[str], str]:
    """Recipients a delivery event should stop mail to, and why ("" = suppress nothing)."""
    data = payload.get("data") or {}
    recipients = [a for a in (data.get("to") or []) if a]
    event = payload.get("type")
    if not recipients:
        return [], ""
    if event == "email.complained":
        return recipients, "spam complaint"
    if event == "email.bounced":
        kind = ((data.get("bounce") or {}).get("type") or "").lower()
        # Only permanent failures. A transient bounce (full mailbox, greylisting) must not
        # cost a real user weeks of undeliverable codes, so when in doubt we keep sending.
        if kind in _HARD_BOUNCE_TYPES:
            return recipients, "hard bounce"
        logger.info("bounce not treated as permanent (type=%r)", kind)
    return [], ""


@router.post("/webhooks/resend", include_in_schema=False)
async def resend_webhook(request: Request):
    """Resend delivery events; permanent bounces and spam complaints suppress the address.

    Re-mailing addresses that bounce or complain is what wrecks sender reputation, and a
    spike in either is the clearest signal signup is being used to mail strangers.
    """
    body = await request.body()
    if not _resend_signature_ok(
        request.headers.get("svix-id", ""),
        request.headers.get("svix-timestamp", ""),
        body,
        request.headers.get("svix-signature", ""),
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid webhook signature.")

    event = json.loads(body)
    # EMAIL_BOUNCED / EMAIL_COMPLAINED: alarm markers (M22, infra/ALARMS.md).
    if event.get("type") == "email.bounced":
        logger.info("EMAIL_BOUNCED type=%s", ((event.get("data") or {}).get("bounce") or {}).get("type"))
    elif event.get("type") == "email.complained":
        logger.warning("EMAIL_COMPLAINED")
    recipients, reason = _addresses_to_suppress(event)
    for address in recipients:
        await suppress_email(address, settings.EMAIL_BOUNCE_SUPPRESS_DAYS * 86400)
    if recipients:
        logger.warning("suppressed %s address(es) after %s", len(recipients), reason)
    return {"ok": True}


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
    if not await _username_taken(db, base) and not await reserved_usernames.is_held(db, base):
        return base
    for _ in range(20):
        candidate = f"{base}{secrets.randbelow(10000):04d}"[:USERNAME_MAX]
        if not await _username_taken(db, candidate) and not await reserved_usernames.is_held(db, candidate):
            return candidate
    return f"user{secrets.randbelow(10_000_000):07d}"


# Email signup + verification

@router.post(
    "/signup",
    response_model=SignupPendingResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(5, 60, "signup"))],
)
async def signup(request: Request, data: SignupRequest, db: AsyncSession = Depends(get_db)):
    """Create an unverified account and email a code. No tokens until verify-email."""
    # Before anything else, and before any mail: a signup flood rotates both the email and
    # the IP, so this is the only control that keys on something the attacker can't cycle.
    try:
        await verify_captcha(data.captcha_token, client_ip(request))
    except CaptchaError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    if _is_disposable(data.email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please sign up with a permanent email address.",
        )
    if age_on(data.date_of_birth) < MIN_AGE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TOO_YOUNG)
    existing = await _get_user_by_email(db, data.email)
    if existing is not None:
        if existing.is_verified:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )
        if existing.google_sub or existing.apple_sub:
            # A Google/Apple account whose email the provider didn't vouch for. Resuming
            # "signup" on it would let a stranger put their own password on a live account.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )
        claim = await reserved_usernames.check_claim(db, data.username, data.claim_password)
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
        existing.date_of_birth = data.date_of_birth
        existing.hashed_password = await hash_password_async(data.password)
        existing.search_text = _user_search_text(existing)
        await reserved_usernames.hold_claim(db, existing, claim)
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

    claim = await reserved_usernames.check_claim(db, data.username, data.claim_password)
    if await _username_taken(db, data.username):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That username is already taken.",
        )

    user = User(
        email=data.email,
        username=data.username,
        display_name=data.display_name,
        hashed_password=await hash_password_async(data.password),
        is_verified=False,
        date_of_birth=data.date_of_birth,
    )
    user.search_text = _user_search_text(user)
    db.add(user)
    try:
        if claim is not None:
            await db.flush()  # assigns user.id
            claim.claimed_by_id = user.id
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # Lost a race on email or username uniqueness.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email or username already taken.",
        )

    # Deliberately not indexed here: the account is unverified, so is_indexable_user
    # excludes it. It enters the index at /verify-email instead.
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
    code_hash, _ = stored
    attempt = await claim_verification_attempt(data.email)
    if attempt < 0:
        raise bad_code
    if attempt > settings.EMAIL_CODE_MAX_ATTEMPTS:
        await clear_verification_code(data.email)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many incorrect attempts. Request a new code.",
        )

    if not verify_verification_code(data.code, code_hash):
        raise bad_code

    await clear_verification_code(data.email)
    user.is_verified = True
    await reserved_usernames.finish_held_claims(db, user)
    await db.commit()
    # Verification, not signup, is when a profile becomes findable - is_indexable_user
    # requires is_verified so a signup flood can't fill search with junk profiles.
    search_tasks.enqueue_user_sync(user.id)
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
        await check_nonce(identity, data.nonce)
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
        await check_nonce(identity, data.nonce)
    except SocialAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    tokens = await _social_login(db, identity, data)
    if data.authorization_code:
        await _keep_apple_refresh_token(db, identity, data.authorization_code)
    return tokens


async def _keep_apple_refresh_token(db: AsyncSession, identity, code: str) -> None:
    """Best-effort: without it the account still works, it just can't be revoked at Apple."""
    refresh = await apple_signin.exchange_code(identity.audience, code)
    if not refresh:
        return
    user = await db.scalar(select(User).where(User.apple_sub == identity.sub))
    if user is not None:
        user.apple_refresh_token = apple_signin.seal(identity.audience, refresh)
        await db.commit()


def _link_provider(user: User, identity: SocialIdentity) -> None:
    """Attach a provider login to the account that already has its (provider-verified) email.

    If that account was never verified, whoever created it never proved they own the address,
    so its password is not the owner's: anyone can sign up with someone else's email and wait
    for them to arrive through Google or Apple. Dropping the password closes that takeover;
    the real owner can set one afterwards."""
    setattr(user, f"{identity.provider}_sub", identity.sub)
    if not user.is_verified:
        user.hashed_password = None
        user.is_verified = True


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
            if not identity.email_verified:
                # The provider doesn't vouch for this address, so it proves nothing about
                # who owns the account that already uses it.
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email already exists. Log in with your password.",
                )
            _link_provider(user, identity)
            await reserved_usernames.finish_held_claims(db, user)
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
            if existing is None or not identity.email_verified:
                raise
            _link_provider(existing, identity)
            await reserved_usernames.finish_held_claims(db, existing)
            await db.commit()
            user = existing

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Account disabled"
        )
    # Unconditional: this login may have created the account or promoted it to verified
    # (step 2 links a provider and can flip is_verified). Syncing an unchanged user is a
    # harmless upsert, and getting it wrong means a real profile never becomes findable.
    search_tasks.enqueue_user_sync(user.id)
    return await _issue_tokens(user.id, db, data.device, is_new_user=created)


# Password reset (logged out) + change (logged in)

@router.post(
    "/forgot-password",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit(5, 300, "forgot"))],
)
async def forgot_password(data: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Email a reset code. Always 202 so it never reveals whether the email exists."""
    user = await _get_user_by_email(db, data.email)
    # Only send to a real, verified, password-capable account, so probing an unknown
    # address never consumes that address's daily quota.
    if user is not None and user.is_verified and user.hashed_password:
        if await _may_send_code("pwreset", data.email):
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
    code_hash, _ = stored
    attempt = await claim_password_reset_attempt(data.email)
    if attempt < 0:
        raise bad_code
    if attempt > settings.EMAIL_CODE_MAX_ATTEMPTS:
        await clear_password_reset_code(data.email)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many incorrect attempts. Request a new code.",
        )
    if not verify_verification_code(data.code, code_hash):
        raise bad_code

    user = await _get_user_by_email(db, data.email)
    if user is None:
        raise bad_code
    await clear_password_reset_code(data.email)
    user.hashed_password = await hash_password_async(data.password)
    await db.commit()
    # Stolen-password defence: invalidate every existing session + device.
    await end_all_sessions(db, user.id)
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
        if not await verify_password_async(data.current_password, current_user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect.",
            )
    # (social-only accounts have no current password; use /auth/set-password)
    current_user.hashed_password = await hash_password_async(data.password)
    await db.commit()
    # Sign out every other session, then re-register this device with fresh tokens.
    await end_all_sessions(db, current_user.id)
    await remove_all_devices(db, current_user.id)
    await _safe_security_email(
        current_user.email, "Your password was changed",
        "Your MusicRant password was just changed and other devices were signed out.",
    )
    return await _issue_tokens(current_user.id, db, data.device)


# Availability checks (signup/profile UX)

@router.get(
    "/check-username",
    response_model=UsernameAvailabilityResponse,
    dependencies=[Depends(rate_limit(30, 60, "checkuser"))],
)
async def check_username(username: str, db: AsyncSession = Depends(get_db)):
    try:
        username = normalize_username(username)
    except ValueError:
        return UsernameAvailabilityResponse(available=False)
    if await reserved_usernames.find(db, username) is not None:
        return UsernameAvailabilityResponse(available=False, reserved=True)
    free = username.lower() not in reserved_usernames.PROTECTED_USERNAMES
    return UsernameAvailabilityResponse(available=free and not await _username_taken(db, username))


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
async def login(request: Request, data: LoginRequest, db: AsyncSession = Depends(get_db)):
    """Log in with either email or username + password (see D4 notes in core/ratelimit)."""
    identifier = data.identifier.strip()
    ip = client_ip(request)

    locked = await login_ip_lock_remaining(identifier, ip)
    if locked > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(locked)},
        )
    if await login_needs_captcha(identifier):
        if not captcha_enabled():
            # No captcha configured: fall back to the old per-account lock.
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed attempts. Try again later.",
                headers={"Retry-After": str(settings.LOGIN_LOCKOUT_SECONDS)},
            )
        # One solve per attempt (hCaptcha tokens are single-use). A failed or missing
        # captcha is not a password failure and locks nothing.
        try:
            await verify_captcha(data.captcha_token, ip)
        except CaptchaError as exc:
            raise HTTPException(status_code=status.HTTP_428_PRECONDITION_REQUIRED, detail=str(exc))

    if "@" in identifier:
        query = select(User).where(User.email == identifier.lower())
    else:
        query = select(User).where(func.lower(User.username) == identifier.lower())
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    # Constant-ish behaviour: a social-only account has no password to verify.
    if not user or not user.hashed_password or not await verify_password_async(
        data.password, user.hashed_password
    ):
        await register_login_failure(identifier, ip)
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

    await clear_login_failures(identifier, ip)
    if password_needs_rehash(user.hashed_password):
        # old bcrypt hash: store the same password as Argon2id now that we have it in hand
        user.hashed_password = await hash_password_async(data.password)
        await db.commit()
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
    # Only for accounts without one: replacing an existing password must go through
    # /change-password, which checks the current one. Otherwise a stolen session could
    # take the account over by setting its own password.
    if current_user.hashed_password is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This account already has a password. Use change password instead.",
        )
    current_user.hashed_password = await hash_password_async(data.password)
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
        jti = str(payload["jti"])
        user_id = int(payload["sub"])
        # Tokens from before families existed are the root of their own family.
        family = str(payload.get("fam") or jti)
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        raise exc

    # Single use, atomically (D2): two requests with one token can no longer both mint a
    # session. A retry within REFRESH_GRACE_SEC (a response lost on a bad connection) gets
    # the same pair again; an old token used later, while its family is still live, means
    # someone else has a copy, and the whole family is signed out.
    outcome = await claim_refresh_token(jti, user_id, family)
    if outcome == REFRESH_PENDING:
        for _ in range(50):  # the winner is mid-mint; up to ~5s
            await asyncio.sleep(0.1)
            outcome = await read_refresh_result(jti) or "invalid"
            if outcome != REFRESH_PENDING:
                break
        else:
            # Not 401: the app would sign out. A 503 keeps its tokens for a retry.
            raise HTTPException(status_code=503, detail="Try again", headers={"Retry-After": "1"})
    if outcome.startswith("{"):
        return TokenResponse(**json.loads(outcome))
    if outcome == "reused":
        live = await revoke_refresh_family(family, user_id)
        if live:
            await remove_device_by_jti(db, live)
        await end_session(db, user_id, family)
        logger.warning("refresh token reuse: user=%s family=%s; family signed out", user_id, family)
        # Since D19 a backup no longer carries tokens, so a reuse is a real warning sign.
        owner = await db.get(User, user_id)
        if owner is not None and owner.email:
            await _safe_security_email(
                owner.email, "A device was signed out",
                "We signed out one of your devices because its sign-in was used from two places "
                "at once. If that wasn't you, change your password.",
            )
        raise exc
    if outcome != "claimed":
        raise exc

    try:
        access_token = create_access_token(user_id, family)
        new_refresh, new_jti = create_refresh_token(user_id, family)
        await store_refresh_token(new_jti, user_id, family)
        await rotate_device(db, jti, new_jti, data.device)
    except BaseException:
        await release_refresh_claim(jti, user_id, family)
        raise
    await publish_refresh_result(
        jti, json.dumps({"access_token": access_token, "refresh_token": new_refresh})
    )
    return TokenResponse(access_token=access_token, refresh_token=new_refresh)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(data: LogoutRequest, db: AsyncSession = Depends(get_db)):
    try:
        payload = decode_token(data.refresh_token)
        if payload.get("type") == "refresh":
            family = await revoke_refresh_token(payload["jti"], int(payload["sub"]))
            await remove_device_by_jti(db, payload["jti"])
            await end_session(db, int(payload["sub"]), family)
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        pass


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Revoke every refresh token + device for the user (sign out everywhere)."""
    await end_all_sessions(db, current_user.id)
    await remove_all_devices(db, current_user.id)


@router.get("/me", response_model=UserResponse)
async def me(current_user: User = Depends(get_current_user)):
    return current_user
