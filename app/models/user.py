import enum
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Column, Date, DateTime, Enum as SQLEnum, Float, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy import event
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import SearchableMixin
from app.utils.age import ADULT_AGE, age_on

user_follows = Table(
    "user_follows",
    Base.metadata,
    Column("follower_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("followed_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    # The pk answers "who does X follow"; this answers "who follows X" (followers list, and the
    # follows-you flag on every profile).
    Index("ix_user_follows_followed", "followed_id", "follower_id"),
)


class UserBlock(Base):
    """blocker hides/severs from blocked: mutual invisibility, no interaction, follows removed."""

    __tablename__ = "user_blocks"
    __table_args__ = (UniqueConstraint("blocker_id", "blocked_id", name="uq_user_block"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    blocker_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    blocked_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserMute(Base):
    """muter silently hides muted (feed + notifications); muted is unaffected/unaware."""

    __tablename__ = "user_mutes"
    __table_args__ = (UniqueConstraint("muter_id", "muted_id", name="uq_user_mute"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    muter_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    muted_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SubscriptionTier(str, enum.Enum):
    FREE = "free"
    BASIC = "basic"  # LOUD
    PRO = "pro"      # DEAFENING


class SubscriptionStatus(str, enum.Enum):
    NONE = "none"          # free user, no paid entitlement
    TRIALING = "trialing"  # in the 7-day DEAFENING free trial
    ACTIVE = "active"      # paying (full or founder rate; see is_founder)
    COMPED = "comped"      # premium granted by an admin, no charge


class UserRole(str, enum.Enum):
    USER = "user"            # default
    ADMIN = "admin"          # can moderate (e.g. approve/disapprove user covers)
    SUPERUSER = "superuser"  # everything an admin can do, plus future elevated ops


class SearchCategory(str, enum.Enum):
    MUSIC = "MUSIC"
    OUTFIT = "OUTFIT"


class MentionPolicy(str, enum.Enum):
    """Who may @-mention this user (a disallowed mention renders as plain text, no notify)."""
    EVERYONE = "EVERYONE"
    FOLLOWING = "FOLLOWING"  # only people the user follows
    NOBODY = "NOBODY"


class User(SearchableMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(50))
    # nullable: social-only accounts have no password until they set one
    hashed_password: Mapped[str | None] = mapped_column(String(255))

    @property
    def has_password(self) -> bool:
        """False for Google/Apple-only accounts (they can add one via /auth/set-password)."""
        return self.hashed_password is not None
    # private: never in a public response; null until the app has asked (Google/Apple sign-ups)
    date_of_birth: Mapped[date | None] = mapped_column(Date)

    @property
    def needs_birthdate(self) -> bool:
        return self.date_of_birth is None

    @property
    def limit_ads(self) -> bool:
        """Under 18, or age unknown: ads must not be personalized."""
        return self.date_of_birth is None or age_on(self.date_of_birth) < ADULT_AGE

    # stable per-provider subject IDs; the join key for returning social sign-ins
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    apple_sub: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    # admin moderation suspension (distinct from deletion); blocks auth, reversible
    is_suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    # when the suspension lifts by itself; null while suspended = permanent until an admin lifts it
    suspended_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspension_reason: Mapped[str | None] = mapped_column(String(500))
    suspended_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # set on deletion request; a scheduled job purges PII after the grace window
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Sign in with Apple refresh token, encrypted (integrations/apple_signin); revoked on deletion
    apple_refresh_token: Mapped[str | None] = mapped_column(Text)
    # set when staff approve this user to add videos past the daily soft limit (D9)
    trusted_contributor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trusted_contributor_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # access tokens issued before this are refused (password reset, sign out everywhere)
    sessions_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # {sign-in family: unix time} ended in the last access-token lifetime (see services/sessions)
    revoked_sessions: Mapped[dict | None] = mapped_column(JSONB)
    # set when an admin closed the account rather than the user asking for it
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    closed_reason: Mapped[str | None] = mapped_column(String(500))
    subscription_tier: Mapped[SubscriptionTier] = mapped_column(
        SQLEnum(SubscriptionTier, name="subscriptiontier"), default=SubscriptionTier.FREE
    )
    # when the current paid tier began ("DEAFENING since ..."); null on free
    subscription_tier_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # how the current entitlement is sourced (orthogonal to tier); RevenueCat-driven via webhooks
    subscription_status: Mapped[SubscriptionStatus] = mapped_column(
        SQLEnum(SubscriptionStatus, name="subscriptionstatus"), default=SubscriptionStatus.NONE
    )
    # durable grandfathered-cheaper-rate flag; survives lapsed payment / resubscribe
    is_founder: Mapped[bool] = mapped_column(Boolean, default=False)
    # end of the current paid period / trial / time-boxed comp; null = free or indefinite comp
    subscription_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # admin who granted a comped subscription (audit); null otherwise
    comped_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    comped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    comp_reason: Mapped[str | None] = mapped_column(String(500))
    # What the last store purchase actually cost, so admins can tell a full-price subscriber from
    # someone on an intro/promo rate. Mirrored from the RevenueCat event; null for comps and frees.
    last_purchase_price: Mapped[float | None] = mapped_column(Float)
    last_purchase_currency: Mapped[str | None] = mapped_column(String(8))
    # the store offer/promo code the purchase came through, when it came through one
    purchase_offer_code: Mapped[str | None] = mapped_column(String(64))
    role: Mapped[UserRole] = mapped_column(
        SQLEnum(UserRole, name="userrole"), default=UserRole.USER, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Profile fields (no separate Profile table needed - we own this table)
    banner_picture: Mapped[str | None] = mapped_column(String(500))
    # DEAFENING profile design (layout, background, borders, effects...): an opaque JSON
    # document the app renders; see app/services/profile_design.py for what the server checks.
    # Kept when a subscription lapses (only served while PRO), so it comes back on renewal.
    profile_design: Mapped[dict | None] = mapped_column(JSONB)
    profile_picture: Mapped[str | None] = mapped_column(String(500))
    bio: Mapped[str] = mapped_column(Text, default="")
    pronouns: Mapped[str] = mapped_column(String(100), default="")
    followers_count: Mapped[int] = mapped_column(Integer, default=0)
    following_count: Mapped[int] = mapped_column(Integer, default=0)

    # DEAFENING custom palette: a full 12-field set (4 backgrounds + text/star companions,
    # same shape as utils.colors.COLOR_FIELDS) the user edits themselves. Seeded from the
    # profile picture, then overridable. Effective theme = these if PRO + set, else the
    # profile_picture_* app palette.
    custom_primary_color_light: Mapped[str] = mapped_column(String(7), default="")
    custom_primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    custom_primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    custom_primary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    custom_primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    custom_primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_light: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")

    # The auto-derived text/star companions for the 4 custom backgrounds, kept even when the
    # user overrides the custom_*_text/_star above, so we can recommend them as the best option.
    recommended_primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    recommended_primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    recommended_primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    recommended_primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    recommended_secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    recommended_secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    recommended_secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    recommended_secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")

    # colors from the profile picture, same 12-field treatment as album covers
    profile_picture_primary_color_light: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_light: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")

    # Same 12-field treatment, extracted from the banner picture.
    banner_picture_primary_color_light: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_light: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")

    # Denormalized total review counts
    reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    # Per-type review counts
    project_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    song_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    music_video_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    performance_video_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    cover_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    event_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)


class ReservedUsername(Base):
    """A username staff keep for someone, who claims it with the password
    (services/reserved_usernames). The row goes away once it's claimed."""
    __tablename__ = "reserved_usernames"
    __table_args__ = (Index("uq_reserved_usernames_lower", text("lower(username)"), unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50))
    password_sealed: Mapped[str] = mapped_column(Text)
    reserved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    # an email signup that gave the password but hasn't verified its address yet
    claimed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Device(Base):
    """One row per active session (a logged-in device).

    Identity and FCM token live here; refresh-token validity is in refresh_tokens by
    jti. device_id is the client's stable install ID, falling back to the jti.
    """
    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint("user_id", "device_id", name="uq_devices_user_device"),
        # a push token is moved between sessions by value
        Index("ix_devices_fcm_token", "fcm_token", postgresql_where=text("fcm_token IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[str] = mapped_column(String(255))
    refresh_jti: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    platform: Mapped[str] = mapped_column(String(20), default="")     # ios / android / web
    device_name: Mapped[str | None] = mapped_column(String(100))
    fcm_token: Mapped[str | None] = mapped_column(String(255))        # push notifications
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RefreshToken(Base):
    """One refresh token. A refresh claims the row and inserts the next one of its family
    (the chain of rotations that started at one sign-in); claimed rows are pruned daily."""
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_live_family", "family", postgresql_where=text("claimed_at IS NULL")),
    )

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    family: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SearchHistory(Base):
    __tablename__ = "search_history"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    query: Mapped[str] = mapped_column(String(255))
    category: Mapped[SearchCategory] = mapped_column(
        SQLEnum(SearchCategory, name="searchcategory"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PinnedReview(Base):
    """A post/review a user pinned to their profile. Ordered by `position` (ascending);
    capped per user in the endpoint."""

    __tablename__ = "pinned_reviews"
    __table_args__ = (
        UniqueConstraint("user_id", "review_id", name="uq_pinned_review"),
        Index("ix_pinned_reviews_user_position", "user_id", "position"),
        Index("ix_pinned_reviews_review", "review_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProfileFavorite(Base):
    """One of a user's favourites shown on their profile: up to FAVORITES_PER_TYPE per
    content type, ranked by `position` (0 = their number one)."""

    __tablename__ = "profile_favorites"
    __table_args__ = (
        UniqueConstraint("user_id", "content_type", "object_id", name="uq_profile_favorite"),
        Index("ix_profile_favorites_user_type_position", "user_id", "content_type", "position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Polymorphic target, same vocabulary as reviews/orderings ("projects", "artists", ...)
    content_type: Mapped[str] = mapped_column(String(50))
    object_id: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserSettings(Base):
    """Per-user preferences (1:1 with User). Row is created lazily with defaults on first
    read/write. Notification toggles gate both the in-app feed and push."""

    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # master push switch + per-type notification toggles (apply to in-app + push)
    push_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_likes: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_replies: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_reposts: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_follows: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_mentions: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_messages: Mapped[bool] = mapped_column(Boolean, default=True)
    # who may @-mention this user (separate from notif_mentions, which gates the ping)
    mention_policy: Mapped[MentionPolicy] = mapped_column(
        SQLEnum(MentionPolicy, name="mentionpolicy"), default=MentionPolicy.EVERYONE
    )
    # marketing/product emails (security emails are always sent, not gated here)
    email_marketing: Mapped[bool] = mapped_column(Boolean, default=True)
    # the DM quick-reaction bar, in order (first = double-tap); null = the default set
    quick_reactions: Mapped[list[str] | None] = mapped_column(ARRAY(String(16)), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


@event.listens_for(User.subscription_tier, "set", active_history=True)
def _stamp_tier_since(target, value, oldvalue, initiator):
    """Every path that changes a tier (webhook, comp, sweeper, dev switch) goes through here."""
    if value == oldvalue:
        return
    paid = value not in (None, SubscriptionTier.FREE)
    target.subscription_tier_since = datetime.now(timezone.utc) if paid else None
