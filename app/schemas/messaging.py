"""Request/response schemas for the messaging REST endpoints. Response shapes mirror the
dicts produced by services.messaging_serialize."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.user import SubscriptionTier
from app.utils.links import check_gif, require_gif_url

from app.schemas.common import (
    ArtistSummary, Colors12, CoverRef, EventSeriesSummary, EventSummary, MusicVideoSummary,
    PerformanceSummary, ProjectSummary, SongSummary,
)


# Requests

class StartDMRequest(BaseModel):
    user_id: int = Field(ge=1)


class CreateGroupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    member_ids: list[int] = Field(min_length=1, max_length=250)


class SendMessageRequest(BaseModel):
    type: Literal["TEXT", "IMAGE", "VIDEO", "GIF", "AUDIO"] = "TEXT"
    text: str | None = None
    media_token: str | None = None        # upload token for an IMAGE/VIDEO (read back from storage)
    video_job: int | None = None          # VIDEO: a finished job from POST /videos (preferred)
    sha256: str | None = Field(default=None, max_length=64)  # content hash, for reuse
    gif_url: str | None = Field(default=None, max_length=500)  # GIPHY/KLIPY URL (hot-linked, nothing stored)
    gif_id: str | None = Field(default=None, max_length=255)  # KLIPY only: "klipy:<kind>:<slug>"
    gif_still_url: str | None = Field(default=None, max_length=500)  # a clip's animated preview
    width: int = Field(default=0, ge=0, le=10000)
    height: int = Field(default=0, ge=0, le=10000)
    duration_ms: int | None = Field(default=None, ge=0, le=305_000)  # AUDIO: the clip's length

    @field_validator("gif_url")
    @classmethod
    def _provider_only(cls, v: str | None) -> str | None:
        return require_gif_url(v) if v else v

    @model_validator(mode="after")
    def _gif_consistent(self):
        if self.type == "GIF" and self.gif_url:
            check_gif(self.gif_url, self.gif_id, self.gif_still_url)
        return self
    replying_to_id: int | None = None
    client_msg_id: str | None = Field(default=None, max_length=64)
    # IMAGE/VIDEO only: each recipient may open it this many times (1 or 2); None = keep in chat.
    view_limit: Literal[1, 2] | None = None


class EditMessageRequest(BaseModel):
    text: str


class ReactionRequest(BaseModel):
    emoji: str = Field(min_length=1, max_length=16)


class MediaUploadRequest(BaseModel):
    kind: Literal["image", "video", "audio"]
    content_type: str = Field(default="image/jpeg", max_length=100)
    size: int = Field(default=1, gt=0)
    # Lets the server skip the upload entirely when this sender already stored these bytes.
    sha256: str | None = Field(default=None, max_length=64)


class AddMembersRequest(BaseModel):
    user_ids: list[int] = Field(min_length=1, max_length=250)


class UpdateGroupRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)


class MuteRequest(BaseModel):
    # None = until unmuted
    minutes: int | None = Field(None, ge=1, le=60 * 24 * 365)


class MarkReadRequest(BaseModel):
    up_to_message_id: int = Field(ge=1, le=2**62)


class ShareRequest(BaseModel):
    """Share one entity into one or more conversations (the share-sheet flow)."""
    content_type: str
    object_id: int = Field(ge=1)
    conversation_ids: list[int] = Field(min_length=1, max_length=20)
    text: str | None = Field(default=None, max_length=2000)  # optional caption


# Responses

class UserMini(BaseModel):
    id: int
    username: str
    display_name: str | None
    profile_picture: str | None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE


class ReactionOut(BaseModel):
    user_id: int
    emoji: str


class ReplyPreview(BaseModel):
    id: int
    sender_id: int | None
    type: str
    text: str | None
    is_deleted: bool
    gif_id: str | None = None


class SharedReviewPreview(BaseModel):
    id: int
    kind: str
    stars: float | None
    text: str
    content_type: str | None  # what the review is of (null for posts/replies)
    object_id: int | None
    author: UserMini | None


class SharedEntity(BaseModel):
    """Compact preview of a shared post/review, profile, or catalog object. Exactly one of
    the payload fields is set (per content_type); available=False when the target is gone."""
    content_type: str
    object_id: int
    available: bool = True
    user: UserMini | None = None
    review: SharedReviewPreview | None = None
    song: SongSummary | None = None
    project: ProjectSummary | None = None
    artist: ArtistSummary | None = None
    music_video: MusicVideoSummary | None = None
    performance: PerformanceSummary | None = None
    event: EventSummary | None = None
    event_series: EventSeriesSummary | None = None
    cover: CoverRef | None = None


class MessageResponse(BaseModel):
    id: int
    conversation_id: int
    sender_id: int | None
    type: str
    text: str | None
    media_url: str | None
    poster_url: str | None = None
    gif_id: str | None = None
    width: int
    height: int
    duration_ms: int | None = None
    time: datetime
    edited_at: datetime | None
    is_deleted: bool
    replying_to_id: int | None
    reply_preview: ReplyPreview | None
    shared: SharedEntity | None = None
    client_msg_id: str | None
    reactions: list[ReactionOut] = []
    forwarded: bool = False
    # SYSTEM messages: {"action", "actor_id", "actor_name", "target_ids", "target_names", "name"?}
    system: dict | None = None
    # View-once/twice media: the limit, and recipient user id (as a string key) -> times opened.
    # media_url/poster_url are always null for these; POST /messages/{id}/view hands them out.
    view_limit: int | None = None
    views: dict[str, int] = {}


class ViewMediaResponse(BaseModel):
    """One opening of a view-limited photo/video."""
    media_url: str | None
    poster_url: str | None = None
    type: str
    width: int = 0
    height: int = 0
    views_left: int


class MessageHistoryResponse(BaseModel):
    items: list[MessageResponse]
    next_cursor: int | None = None  # oldest message id of this page; pass back to load older


class ShareResult(BaseModel):
    conversation_id: int
    message_id: int


class ShareResponse(BaseModel):
    results: list[ShareResult]


class ConversationSummary(Colors12):
    id: int
    is_group: bool
    name: str | None
    picture: str | None
    other_user: UserMini | None
    member_count: int | None
    latest_message_id: int | None
    latest_message_text: str
    latest_message_sender_id: int | None
    latest_message_time: datetime | None
    last_activity_at: datetime | None
    unread_count: int
    muted: bool
    muted_until: datetime | None = None
    accepted: bool
    role: str
    # An admin removed the viewer: read-only, with the history up to their removal.
    removed: bool = False


class ConversationsResponse(BaseModel):
    items: list[ConversationSummary]
    next_cursor: str | None = None  # last_activity_at iso of the last row, for keyset paging


class ParticipantOut(BaseModel):
    user: UserMini
    role: str
    accepted: bool
    last_read_message_id: int | None
    last_delivered_message_id: int | None


class ConversationDetail(ConversationSummary):
    participants: list[ParticipantOut] = []
    # The shared chat theme; null = none set. theme_colors holds the 12 COLOR_FIELDS.
    theme_background: str | None = None
    theme_colors: dict[str, str] | None = None


class ThemeColorsRequest(BaseModel):
    """Colors someone picked for the chat: their bubbles (primary) and the second accent."""
    primary: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    secondary: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")


class MediaAccessResponse(BaseModel):
    """Signed cookies for DM media, and the host they apply to."""
    cookies: dict[str, str]
    expires_in: int
    domain: str


class ForwardRequest(BaseModel):
    """Send an existing message's media on to other conversations."""
    conversation_ids: list[int] = Field(min_length=1, max_length=20)
    text: str | None = Field(default=None, max_length=2000)


class ForwardManyRequest(BaseModel):
    """Forward several messages (any type) to several conversations; text is an optional note."""
    message_ids: list[int] = Field(min_length=1, max_length=50)
    conversation_ids: list[int] = Field(min_length=1, max_length=20)
    text: str | None = Field(default=None, max_length=2000)


class SharedLink(BaseModel):
    """One URL found in a message, flattened so a message with several appears once each."""
    message_id: int
    sender_id: int | None
    url: str
    time: datetime


class LinksResponse(BaseModel):
    items: list[SharedLink]
    next_cursor: int | None = None
