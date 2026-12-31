import re
import unicodedata
from datetime import date, datetime

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.models.user import MentionPolicy, SubscriptionTier
from app.schemas.auth import _normalize_display_name, _normalize_username
from app.schemas.common import Colors12, OrderingObject
from app.schemas.review import ReviewResponse
from app.utils.age import check_birthdate

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _check_hex(v: str | None) -> str | None:
    if v is None or v == "":
        return v
    if not _HEX_RE.match(v):
        raise ValueError("Color must be a hex value like '#1a2b3c'.")
    return v.lower()


# Requests

class ChangeUsernameRequest(BaseModel):
    username: str
    # the reservation's password, when `username` is one staff reserved
    claim_password: str | None = Field(default=None, max_length=64)

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        return _normalize_username(v)


class SetBirthdateRequest(BaseModel):
    date_of_birth: date

    @field_validator("date_of_birth")
    @classmethod
    def _check(cls, v: date) -> date:
        return check_birthdate(v)


class ChangeEmailRequest(BaseModel):
    new_email: EmailStr
    current_password: str | None = None  # required if the account has a password

    @field_validator("new_email")
    @classmethod
    def _lower_email(cls, v: str) -> str:
        return v.lower()


class VerifyEmailChangeRequest(BaseModel):
    code: str = Field(min_length=4, max_length=10)


class UpdateProfileRequest(BaseModel):
    """Partial update; omitted fields are left unchanged. Send display_name="" to clear.
    Custom colors are set separately via PUT /users/me/colors (DEAFENING)."""
    display_name: str | None = None
    bio: str | None = Field(default=None, max_length=500)
    pronouns: str | None = Field(default=None, max_length=100)

    @field_validator("display_name")
    @classmethod
    def _check_display_name(cls, v: str | None) -> str | None:
        return _normalize_display_name(v)


class DeleteAccountRequest(BaseModel):
    current_password: str | None = None  # required if the account has a password
    # the username typed out (with or without @): a deliberate step, not one tap
    confirm_username: str | None = Field(default=None, max_length=100)


class FcmTokenRequest(BaseModel):
    """Update a device's push token without re-logging-in (FCM tokens rotate)."""
    device_id: str = Field(max_length=255)
    fcm_token: str = Field(max_length=255)


# Responses

class DeviceResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    device_id: str
    platform: str
    device_name: str | None
    has_push: bool  # whether an FCM token is registered (we never return the token)
    created_at: datetime
    last_seen_at: datetime


class ImageUploadRequest(BaseModel):
    """The client declares what it is about to PUT, so we can refuse it before signing."""
    content_type: str = Field(max_length=100)
    size: int = Field(gt=0)


class ImageUploadTicket(BaseModel):
    """A presigned S3 PUT. The client sends the raw bytes with these headers, then confirms
    with the media_token."""
    upload_url: str
    headers: dict[str, str]
    media_token: str
    expires_in: int


class ConfirmImageRequest(BaseModel):
    media_token: str = Field(max_length=200)


class ProfileResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    username: str
    display_name: str | None
    bio: str
    pronouns: str
    profile_picture: str | None
    banner_picture: str | None
    has_password: bool = True

    # DEAFENING custom palette (12) + the 8 auto-recommended companions kept for suggestion.
    custom_primary_color_light: str
    custom_primary_color_light_text: str
    custom_primary_color_light_star: str
    custom_primary_color_dark: str
    custom_primary_color_dark_text: str
    custom_primary_color_dark_star: str
    custom_secondary_color_light: str
    custom_secondary_color_light_text: str
    custom_secondary_color_light_star: str
    custom_secondary_color_dark: str
    custom_secondary_color_dark_text: str
    custom_secondary_color_dark_star: str
    recommended_primary_color_light_text: str
    recommended_primary_color_light_star: str
    recommended_primary_color_dark_text: str
    recommended_primary_color_dark_star: str
    recommended_secondary_color_light_text: str
    recommended_secondary_color_light_star: str
    recommended_secondary_color_dark_text: str
    recommended_secondary_color_dark_star: str

    # 12 adaptive colors per image, same treatment as album covers
    profile_picture_primary_color_light: str
    profile_picture_primary_color_dark: str
    profile_picture_secondary_color_light: str
    profile_picture_secondary_color_dark: str
    profile_picture_primary_color_light_text: str
    profile_picture_primary_color_light_star: str
    profile_picture_primary_color_dark_text: str
    profile_picture_primary_color_dark_star: str
    profile_picture_secondary_color_light_text: str
    profile_picture_secondary_color_light_star: str
    profile_picture_secondary_color_dark_text: str
    profile_picture_secondary_color_dark_star: str
    banner_picture_primary_color_light: str
    banner_picture_primary_color_dark: str
    banner_picture_secondary_color_light: str
    banner_picture_secondary_color_dark: str
    banner_picture_primary_color_light_text: str
    banner_picture_primary_color_light_star: str
    banner_picture_primary_color_dark_text: str
    banner_picture_primary_color_dark_star: str
    banner_picture_secondary_color_light_text: str
    banner_picture_secondary_color_light_star: str
    banner_picture_secondary_color_dark_text: str
    banner_picture_secondary_color_dark_star: str

    followers_count: int
    following_count: int
    reviews_count: int


_BG_FIELDS = ("primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark")


class CustomColorsRequest(BaseModel):
    """A DEAFENING user's 4 chosen backgrounds; text/star companions auto-derive unless an
    optional override is given. All values are #rrggbb."""
    primary_color_light: str
    primary_color_dark: str
    secondary_color_light: str
    secondary_color_dark: str
    primary_color_light_text: str | None = None
    primary_color_light_star: str | None = None
    primary_color_dark_text: str | None = None
    primary_color_dark_star: str | None = None
    secondary_color_light_text: str | None = None
    secondary_color_light_star: str | None = None
    secondary_color_dark_text: str | None = None
    secondary_color_dark_star: str | None = None

    @field_validator("*")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        return _check_hex(v)

    @model_validator(mode="after")
    def _backgrounds_required(self):
        for bg in _BG_FIELDS:
            if not getattr(self, bg):
                raise ValueError(f"{bg} is required and must be a hex color.")
        return self

    def backgrounds(self) -> dict[str, str]:
        return {bg: getattr(self, bg) for bg in _BG_FIELDS}

    def overrides(self) -> dict[str, str]:
        comps = [f"{bg}_{k}" for bg in _BG_FIELDS for k in ("text", "star")]
        return {c: getattr(self, c) for c in comps if getattr(self, c)}


class FavoriteItem(BaseModel):
    object_id: int
    rank: int  # 1 = their number one
    object: OrderingObject


class FavoriteCategory(BaseModel):
    """One category of a user's profile favourites, in rank order."""
    content_type: str
    items: list[FavoriteItem]


class SetFavoritesRequest(BaseModel):
    """The whole category, in rank order (first = number one). Empty clears it."""
    object_ids: list[int] = Field(max_length=50)


class PublicProfileResponse(BaseModel):
    """A user's profile as seen by someone else (or logged out). Colors are the effective
    theme (custom if the user is DEAFENING + customized, else the app palette)."""
    id: int
    username: str
    display_name: str | None
    bio: str
    pronouns: str
    profile_picture: str | None
    banner_picture: str | None
    subscription_tier: str
    subscription_tier_since: datetime | None = None
    is_founder: bool
    colors: Colors12
    banner_colors: Colors12
    followers_count: int
    following_count: int
    reviews_count: int
    posts_count: int = 0
    # viewer-relative (false when logged out)
    is_self: bool = False
    is_following: bool = False
    follows_you: bool = False
    is_muted: bool = False
    pinned: list[ReviewResponse] = []
    # DEAFENING profile design (null for everyone else, and for a lapsed subscriber).
    design: dict | None = None
    # Non-empty favourites categories only, in display order.
    favorites: list[FavoriteCategory] = []


DEFAULT_QUICK_REACTIONS = ["❤️", "😂", "👍", "😮", "😢", "🔥"]
QUICK_REACTIONS_MAX = 8


class UserSettingsResponse(BaseModel):
    model_config = {"from_attributes": True}
    push_enabled: bool
    notif_likes: bool
    notif_replies: bool
    notif_reposts: bool
    notif_follows: bool
    notif_mentions: bool
    notif_messages: bool
    email_marketing: bool
    mention_policy: MentionPolicy
    quick_reactions: list[str] = DEFAULT_QUICK_REACTIONS

    @field_validator("quick_reactions", mode="before")
    @classmethod
    def _default_reactions(cls, v):
        return v or list(DEFAULT_QUICK_REACTIONS)


class UpdateSettingsRequest(BaseModel):
    push_enabled: bool | None = None
    notif_likes: bool | None = None
    notif_replies: bool | None = None
    notif_reposts: bool | None = None
    notif_follows: bool | None = None
    notif_mentions: bool | None = None
    notif_messages: bool | None = None
    email_marketing: bool | None = None
    mention_policy: MentionPolicy | None = None
    quick_reactions: list[str] | None = Field(default=None, min_length=1, max_length=QUICK_REACTIONS_MAX)

    @field_validator("quick_reactions")
    @classmethod
    def _valid_reactions(cls, v):
        if v is None:
            return v
        out: list[str] = []
        for e in v:
            e = e.strip()
            # An emoji (possibly a multi-codepoint sequence like a flag, keycap or ZWJ family):
            # a pictographic symbol (or a keycap's enclosing mark), and no letters or spaces.
            cats = [unicodedata.category(c) for c in e]
            if (not e or len(e) > 16 or not ({"So", "Me"} & set(cats))
                    or any(c.startswith("L") or c.startswith("Z") for c in cats)):
                raise ValueError("each quick reaction must be a single emoji")
            if e not in out:
                out.append(e)
        return out


class PinReorderRequest(BaseModel):
    review_ids: list[int] = Field(max_length=50)  # desired order, top first


class ConnectionUser(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    username: str
    display_name: str | None
    profile_picture: str | None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE
    is_following: bool = False  # does the viewer follow this person


class ConnectionsResponse(BaseModel):
    items: list[ConnectionUser]
    next_cursor: int | None = None


class ProfilePostItem(BaseModel):
    """A profile-timeline entry: a top-level post/review/repost, plus the owner's own first
    follow-up reply on it if there is one."""
    post: ReviewResponse
    self_reply: ReviewResponse | None = None


class ProfilePostsResponse(BaseModel):
    items: list[ProfilePostItem]
    next_cursor: int | None = None


class ProfileRepliesResponse(BaseModel):
    items: list[ReviewResponse]
    next_cursor: int | None = None
