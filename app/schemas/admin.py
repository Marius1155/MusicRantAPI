from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_password_strength

from app.models.social import ReportStatus
from app.models.user import SubscriptionStatus, SubscriptionTier, UserRole
from app.schemas.auth import _normalize_username
from app.services.moderation import SUSPENSION_DURATIONS

SuspensionDuration = Literal["24h", "3d", "7d", "30d", "permanent"]

# keep the schema literal and the service table from drifting apart
assert set(SUSPENSION_DURATIONS) == set(SuspensionDuration.__args__)


class AdminOverviewResponse(BaseModel):
    """Queue depths for the admin home screen."""
    pending_covers: int
    pending_moderation_reports: int
    pending_data_reports: int
    pending_song_merges: int
    suspended_users: int
    comped_users: int
    pending_contributors: int = 0


class AdminUserResponse(BaseModel):
    """A user as staff see them: the account state, plus where their premium came from."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None
    email: str
    profile_picture: str | None
    role: UserRole
    created_at: datetime

    is_active: bool
    is_verified: bool
    is_suspended: bool
    suspended_until: datetime | None
    suspended_at: datetime | None
    suspension_reason: str | None
    suspended_by_id: int | None
    suspended_by_username: str | None = None
    deleted_at: datetime | None
    closed_reason: str | None

    subscription_tier: SubscriptionTier
    subscription_status: SubscriptionStatus
    subscription_expires_at: datetime | None
    is_founder: bool
    # "admin_free" | "founder_rate" | "paid_discount" | "paid_full" | "trial" | "none"
    premium_source: str
    premium_source_label: str
    comped_by_id: int | None
    comped_by_username: str | None = None
    comped_at: datetime | None
    comp_reason: str | None
    last_purchase_price: float | None
    last_purchase_currency: str | None
    purchase_offer_code: str | None

    followers_count: int
    reviews_count: int


class AdminUserListResponse(BaseModel):
    items: list[AdminUserResponse]
    total: int
    limit: int
    offset: int


class SuspendRequest(BaseModel):
    duration: SuspensionDuration = "7d"
    reason: str | None = Field(default=None, max_length=500)


class CloseAccountRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class RoleChangeRequest(BaseModel):
    role: UserRole


class AdminPasswordResetRequest(BaseModel):
    """A new password for someone's account; null = generate one."""
    password: str | None = Field(default=None, max_length=128)

    @field_validator("password")
    @classmethod
    def _strong(cls, v: str | None) -> str | None:
        if v is not None:
            validate_password_strength(v)
        return v


class AdminPasswordResetResponse(BaseModel):
    """The password now set, shown to the admin once (it isn't stored anywhere readable)."""
    password: str


class ReserveUsernameRequest(BaseModel):
    username: str

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        return _normalize_username(v.strip().removeprefix("@"))


class ReservedUsernameResponse(BaseModel):
    id: int
    username: str
    # only for the person who reserved it and for superusers; null = not yours to see
    password: str | None
    reserved_by_id: int | None
    reserved_by_username: str | None
    # someone signed up with it but hasn't confirmed their email yet
    pending: bool
    can_release: bool
    created_at: datetime


class ReservedUsernameListResponse(BaseModel):
    items: list[ReservedUsernameResponse]
    total: int
    limit: int
    offset: int


class AdminActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    admin_id: int | None
    admin_username: str | None = None
    action: str
    target_type: str
    target_id: int
    # Filled in when the target is a user, so the log can show who rather than an id.
    target_username: str | None = None
    target_display_name: str | None = None
    detail: str | None
    created_at: datetime


class AdminActionListResponse(BaseModel):
    items: list[AdminActionResponse]
    total: int
    limit: int
    offset: int


class AdminReportResponse(BaseModel):
    """A report with enough context to judge it without a second round-trip."""
    id: int
    content_type: str
    object_id: int
    reason: str
    status: ReportStatus
    created_at: datetime
    resolved_at: datetime | None
    resolved_by_id: int | None

    reporter_id: int
    reporter_username: str | None
    # who owns the reported thing (a review's author, or the reported user themselves)
    target_user_id: int | None
    target_username: str | None
    # one-line description of the target: a review excerpt, a username, a track title
    target_preview: str | None
    # how many pending reports this same target has collected
    report_count: int
    # moderation targets get an automated takedown on resolve; data ones are fixed by hand
    category: str


class AdminReportListResponse(BaseModel):
    items: list[AdminReportResponse]
    total: int
    limit: int
    offset: int


class AdminCoverResponse(BaseModel):
    """A pending cover plus what it is a cover of and who submitted it."""
    id: int
    object_id: int
    image: str
    status: str
    position: int

    project_title: str | None
    project_artist: str | None
    # the cover currently live on that project, to compare against
    current_image: str | None

    added_by_id: int | None
    added_by_username: str | None


class AdminCoverListResponse(BaseModel):
    items: list[AdminCoverResponse]
    total: int
    limit: int
    offset: int


class ReplaceCoverRequest(BaseModel):
    """Disapprove a submission and put the admin's own image live in its place."""
    token: str


class AdminContributorResponse(BaseModel):
    """A user in the D9 contributor lists: who they are, and how much they add."""
    user: AdminUserResponse
    resolves_today: int            # new YouTube lookups today (Pacific day)
    limit_today: int               # where they stop today
    videos_today: int
    videos_total: int
    flagged_at: datetime | None = None
    review_decision: str | None = None
    trusted_at: datetime | None = None
    trusted_by_username: str | None = None


class AdminContributorListResponse(BaseModel):
    items: list[AdminContributorResponse]
    total: int
    limit: int
    offset: int


class AdminContributedVideo(BaseModel):
    content_type: str              # "music_videos" | "performance_videos"
    id: int
    title: str
    youtube_id: str | None
    thumbnail: str | None
    created_at: datetime | None


class AdminContributedVideoListResponse(BaseModel):
    items: list[AdminContributedVideo]
    total: int
    limit: int
    offset: int
