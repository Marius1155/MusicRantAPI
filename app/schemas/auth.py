import re
from datetime import date, datetime

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.core.security import validate_password_strength
from app.models.user import SubscriptionTier, UserRole
from app.utils.age import check_birthdate

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.]+$")
USERNAME_MIN, USERNAME_MAX = 3, 30

def _normalize_username(value: str) -> str:
    value = value.strip()
    if not (USERNAME_MIN <= len(value) <= USERNAME_MAX):
        raise ValueError(f"Username must be {USERNAME_MIN}-{USERNAME_MAX} characters.")
    if not USERNAME_RE.match(value):
        raise ValueError("Username may only contain letters, numbers, '_' and '.'.")
    return value


def _normalize_display_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


# Requests

class DeviceInfo(BaseModel):
    """Optional device identity sent with any login, so we can track sessions and
    push notifications. `device_id` should be a stable per-install ID from the client."""
    device_id: str | None = Field(default=None, max_length=255)
    platform: str | None = Field(default=None, max_length=20)      # ios / android / web
    device_name: str | None = Field(default=None, max_length=100)
    fcm_token: str | None = Field(default=None, max_length=255)


class SignupRequest(BaseModel):
    email: EmailStr
    username: str
    password: str
    password_confirm: str
    display_name: str | None = None  # optional
    date_of_birth: date
    # the reservation's password, when `username` is one staff reserved
    claim_password: str | None = Field(default=None, max_length=64)
    # hCaptcha solve. Optional in the schema so the field can ship before the client does;
    # the endpoint rejects a missing token whenever HCAPTCHA_SECRET is configured.
    captcha_token: str | None = None

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        return _normalize_username(v)

    @field_validator("display_name")
    @classmethod
    def _check_display_name(cls, v: str | None) -> str | None:
        return _normalize_display_name(v)

    @field_validator("date_of_birth")
    @classmethod
    def _check_birthdate(cls, v: date) -> date:
        return check_birthdate(v)

    @model_validator(mode="after")
    def _check_passwords(self):
        # Defense-in-depth: the client checks both of these first for instant feedback.
        if self.password != self.password_confirm:
            raise ValueError("Passwords do not match.")
        validate_password_strength(self.password)
        return self


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=4, max_length=10)
    device: DeviceInfo | None = None  # signup completion logs the user in

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()


class ResendCodeRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()


class SocialAuthRequest(BaseModel):
    """Google/Apple sign-in. `id_token` is the provider JWT from the native flow.

    `username`/`display_name` are only used when this token creates a brand-new
    account; for returning users they're ignored. If `username` is omitted on a
    new account we auto-generate one (the client can prompt to change it later).
    """
    id_token: str
    username: str | None = None
    display_name: str | None = None
    device: DeviceInfo | None = None
    # the raw one-time value whose SHA-256 is the token's nonce claim (D11)
    nonce: str | None = Field(default=None, max_length=128)
    # Apple only: the one-time code from the same sign-in, exchanged for a refresh token so
    # the user's Apple tokens can be revoked when they delete their account
    authorization_code: str | None = Field(default=None, max_length=2048)

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str | None) -> str | None:
        return _normalize_username(v) if v is not None else None

    @field_validator("display_name")
    @classmethod
    def _check_display_name(cls, v: str | None) -> str | None:
        return _normalize_display_name(v)


class LoginRequest(BaseModel):
    # Accepts either an email or a username in the same field.
    identifier: str
    password: str
    device: DeviceInfo | None = None
    # required once the account has LOGIN_MAX_FAILURES recent failures (428 until sent)
    captcha_token: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str
    device: DeviceInfo | None = None  # lets the client refresh its FCM token too


class LogoutRequest(BaseModel):
    refresh_token: str


class SetPasswordRequest(BaseModel):
    """Lets a social-only account add an email+password login."""
    password: str
    password_confirm: str

    @model_validator(mode="after")
    def _check_passwords(self):
        if self.password != self.password_confirm:
            raise ValueError("Passwords do not match.")
        validate_password_strength(self.password)
        return self


class ForgotPasswordRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()


class ResetPasswordRequest(BaseModel):
    """Logged-out reset: prove ownership with the emailed code, set a new password."""
    email: EmailStr
    code: str = Field(min_length=4, max_length=10)
    password: str
    password_confirm: str

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()

    @model_validator(mode="after")
    def _check_passwords(self):
        if self.password != self.password_confirm:
            raise ValueError("Passwords do not match.")
        validate_password_strength(self.password)
        return self


class ChangePasswordRequest(BaseModel):
    """Logged-in change: requires the current password (if the account has one)."""
    current_password: str
    password: str
    password_confirm: str
    device: DeviceInfo | None = None  # re-register this device with the fresh tokens

    @model_validator(mode="after")
    def _check_passwords(self):
        if self.password != self.password_confirm:
            raise ValueError("Passwords do not match.")
        validate_password_strength(self.password)
        return self


class AvailabilityResponse(BaseModel):
    available: bool


class UsernameAvailabilityResponse(AvailabilityResponse):
    # held for someone: it can be taken with the reservation's password
    reserved: bool = False


# Responses

class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    is_new_user: bool = False


class SignupPendingResponse(BaseModel):
    """Email signup succeeded but the account is not usable until verified."""
    message: str
    email: EmailStr
    verification_required: bool = True


class UserResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    email: str
    username: str
    display_name: str | None
    is_verified: bool
    subscription_tier: SubscriptionTier
    role: UserRole
    created_at: datetime
    # the app asks for a date of birth before anything else (Google/Apple and older accounts)
    needs_birthdate: bool
    # under 18: the app must ask for non-personalized ads
    limit_ads: bool
