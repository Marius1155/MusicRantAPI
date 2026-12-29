from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.user import SubscriptionTier
from app.models.social import MediaKind, SubReviewTopic
from app.schemas.common import Colors12, OrderingObject
from app.utils.links import check_gif, require_gif_url
from app.services.ratings import ORDERABLE_TYPES, REVIEWABLE_TYPES, VALID_STARS

# absolute ceilings; the endpoint enforces the tier-specific limit on top
_POST_TEXT_CEIL = 2000
_REVIEW_TEXT_CEIL = 20000
_SUBREVIEW_TEXT_CEIL = 5000


def _check_stars(v: float) -> float:
    if float(v) not in VALID_STARS:
        raise ValueError("stars must be one of 0.5, 1.0, ... 5.0")
    return float(v)


# Media upload

class MediaUploadItem(BaseModel):
    """One file the client is about to upload. Size and type are declared so a bad one is
    refused before signing rather than after the transfer."""
    kind: Literal["image", "video"]
    content_type: str = Field(default="image/jpeg", max_length=100)
    size: int = Field(default=1, gt=0)


class MediaUploadRequest(BaseModel):
    items: list[MediaUploadItem] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _check_mix(self):
        kinds = [item.kind for item in self.items]
        if "video" in kinds and len(kinds) > 1:
            raise ValueError("a post may have 1 video OR up to 4 photos, not a mix")
        return self


class SignedUpload(BaseModel):
    """A presigned S3 PUT. Video uses the same shape; the transcode happens after upload."""
    token: str
    kind: str
    upload_url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    expires_in: int = 0


class MediaUploadResponse(BaseModel):
    items: list[SignedUpload]


# Create

class GifRef(BaseModel):
    url: str = Field(max_length=500)
    width: int = Field(ge=1, le=10000)
    height: int = Field(ge=1, le=10000)
    gif_id: str | None = Field(default=None, max_length=255)  # KLIPY only: "klipy:<kind>:<slug>"
    still_url: str | None = Field(default=None, max_length=500)  # a clip's animated preview

    @field_validator("url")
    @classmethod
    def _provider_only(cls, v: str) -> str:
        return require_gif_url(v)

    @model_validator(mode="after")
    def _consistent(self):
        check_gif(self.url, self.gif_id, self.still_url)
        return self


class MentionRef(BaseModel):
    """One @-mention the client resolved at compose time. offset/length locate the @handle
    token in the text for rendering; the server validates and stores by user_id."""
    user_id: int = Field(ge=1)
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=0, ge=0)


class MentionSuggestion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None
    profile_picture: str | None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE


class MentionSuggestionsResponse(BaseModel):
    items: list[MentionSuggestion]


class OrderingItem(BaseModel):
    content_type: str
    object_id: int = Field(ge=1)
    description: str = Field(default="", max_length=500)

    @field_validator("content_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in ORDERABLE_TYPES:
            raise ValueError(f"content_type must be one of {sorted(ORDERABLE_TYPES)}")
        return v


class PostMediaIn(BaseModel):
    """One piece of a post's media, in display order: a new photo (upload token), a finished
    video job (POST /videos), or - edits only - a piece the post already has, by its id."""
    photo: str | None = None
    video_job: int | None = None
    keep: int | None = None

    @model_validator(mode="after")
    def _one(self):
        if sum(x is not None for x in (self.photo, self.video_job, self.keep)) != 1:
            raise ValueError("each media item is exactly one of: photo, video_job, keep")
        return self


class CreatePostRequest(BaseModel):
    text: str = Field(default="", max_length=_POST_TEXT_CEIL)
    parent_id: int | None = None  # set => reply
    ordering: list[OrderingItem] | None = None
    photos: list[str] | None = Field(default=None, max_length=4)  # upload tokens
    video: str | None = None  # upload token (transcoded after the post exists; legacy)
    video_job: int | None = None  # a finished job from POST /videos: the post goes up playable
    gif: GifRef | None = None
    # Photos and videos together, in order (up to 4). Supersedes photos/video_job.
    media: list[PostMediaIn] | None = Field(default=None, max_length=4)
    mentions: list[MentionRef] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def _check(self):
        if self.media and any(m.keep is not None for m in self.media):
            raise ValueError("keep is only for edits")
        media_kinds = [bool(self.photos), bool(self.video or self.video_job), bool(self.gif), bool(self.media)]
        if sum(media_kinds) > 1:
            raise ValueError("a post may have only one of: media, photos, video, gif")
        has_media = any(media_kinds)
        if has_media and self.ordering:
            raise ValueError("a post may have either an ordering or media, not both")
        if not self.text.strip() and not self.ordering and not has_media:
            raise ValueError("a post needs text, an ordering, or media")
        return self


class SubReviewItem(BaseModel):
    topic: SubReviewTopic
    stars: float
    text: str = Field(default="", max_length=_SUBREVIEW_TEXT_CEIL)

    _v = field_validator("stars")(_check_stars)


class CreateReviewRequest(BaseModel):
    content_type: str
    object_id: int = Field(ge=1)
    stars: float
    title: str = Field(default="", max_length=255)
    text: str = Field(default="", max_length=_REVIEW_TEXT_CEIL)
    subreviews: list[SubReviewItem] | None = Field(default=None, max_length=20)
    song_ranking: list[int] | None = Field(default=None, max_length=200)  # ordered song ids, project reviews only
    mentions: list[MentionRef] | None = Field(default=None, max_length=50)

    _v = field_validator("stars")(_check_stars)

    @field_validator("content_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in REVIEWABLE_TYPES:
            raise ValueError(f"content_type must be one of {sorted(REVIEWABLE_TYPES)}")
        return v

    @model_validator(mode="after")
    def _check(self):
        if self.song_ranking is not None and self.content_type != "projects":
            raise ValueError("song_ranking is only allowed on project reviews")
        if self.subreviews:
            topics = [s.topic for s in self.subreviews]
            if len(topics) != len(set(topics)):
                raise ValueError("duplicate subreview topic")
        return self


# Edit

class EditPostRequest(BaseModel):
    text: str = Field(max_length=_POST_TEXT_CEIL)
    mentions: list[MentionRef] | None = Field(default=None, max_length=50)  # full replacement when provided
    # Either replaces all of the post's media when provided (the text-only edit sends neither):
    # `media` in its new order ([] removes it all), or a single `gif`.
    media: list[PostMediaIn] | None = Field(default=None, max_length=4)
    gif: GifRef | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.gif is not None and self.media:
            raise ValueError("a post may have a gif or media, not both")
        keeps = [m.keep for m in self.media or [] if m.keep is not None]
        if len(keeps) != len(set(keeps)):
            raise ValueError("duplicate media item")
        return self


class EditReviewRequest(BaseModel):
    stars: float | None = None
    title: str | None = Field(default=None, max_length=255)
    text: str | None = Field(default=None, max_length=_REVIEW_TEXT_CEIL)
    subreviews: list[SubReviewItem] | None = Field(default=None, max_length=20)  # full replacement when provided
    mentions: list[MentionRef] | None = Field(default=None, max_length=50)  # full replacement when provided

    @field_validator("stars")
    @classmethod
    def _v(cls, v):
        return None if v is None else _check_stars(v)


# Responses

class MediaResponse(BaseModel):
    # Lets an edit keep (and reorder) the pieces it doesn't replace.
    id: int | None = None
    kind: MediaKind
    url: str
    width: int
    height: int
    # Video only, and null until the transcode finishes; the client shows its own placeholder
    # until then rather than guessing a URL. A KLIPY clip's animated preview.
    poster_url: str | None = None
    gif_id: str | None = None


class SubReviewResponse(BaseModel):
    topic: SubReviewTopic
    stars: float
    text: str
    position: int


class OrderingItemResponse(BaseModel):
    position: int
    content_type: str
    object_id: int
    description: str
    # The resolved card (title/image/artists). None if the object is gone or unresolvable.
    object: OrderingObject | None = None


class MentionOut(BaseModel):
    user_id: int
    username: str
    display_name: str | None
    offset: int
    length: int


class PostAuthor(BaseModel):
    """The author of a post/review, embedded so cards render without a second lookup."""
    id: int
    username: str
    display_name: str | None
    profile_picture: str | None
    # "free" | "basic" (LOUD) | "pro" (DEAFENING)
    subscription_tier: str
    is_founder: bool
    # Effective 12-color theme: the custom palette if DEAFENING + set, else the app palette.
    colors: Colors12


class LikedBy(BaseModel):
    id: int
    username: str
    display_name: str | None
    others_count: int = 0


class ReviewResponse(BaseModel):
    id: int
    user_id: int
    author: PostAuthor | None = None
    kind: str  # "review" | "post" | "reply" | "repost"
    stars: float | None
    title: str
    text: str
    content_type: str | None
    object_id: int | None
    reviewed_object: OrderingObject | None = None
    parent_id: int | None
    root_id: int | None
    repost_of_id: int | None
    is_latest: bool
    is_deleted: bool
    # A review's live versions by this author for this object, itself included (1 = never re-reviewed).
    versions_count: int = 1
    likes_count: int
    comments_count: int
    reposts_count: int
    bookmarks_count: int
    date_created: datetime
    date_updated: datetime
    media: list[MediaResponse] = []
    ordering: list[OrderingItemResponse] | None = None
    subreviews: list[SubReviewResponse] = []
    mentions: list[MentionOut] = []
    repost_of: "ReviewResponse | None" = None  # embedded original for a repost
    parent: "ReviewResponse | None" = None      # the post/reply this is a reply to (shallow)
    liked_by: LikedBy | None = None
    # viewer-relative interaction state (false when logged out)
    liked: bool = False
    reposted: bool = False
    bookmarked: bool = False
    author_replied: bool = False  # the author replied under it (a self-thread)


class ThreadResponse(BaseModel):
    items: list[ReviewResponse]
    total: int
    limit: int
    offset: int


class SongRankingEntry(BaseModel):
    position: int
    song_id: int
    title: str


class SongRankingResponse(BaseModel):
    """Prepopulated, not-yet-saved song ranking scaffold for a project review."""
    project_id: int
    items: list[SongRankingEntry]


# Listing responses

class ObjectReviewsResponse(BaseModel):
    items: list[ReviewResponse]
    next_cursor: int | None = None  # next offset, or null at the end


class ReplyItem(BaseModel):
    """A reply plus the original post author's first reply to it (inlined for context)."""
    reply: ReviewResponse
    op_reply: ReviewResponse | None = None


class RepliesResponse(BaseModel):
    items: list[ReplyItem]
    next_cursor: int | None = None


class ReviewVersionsResponse(BaseModel):
    """Older, superseded versions of a user's review of an object (newest-first)."""
    items: list[ReviewResponse]
    next_cursor: int | None = None


class ReviewHistoryResponse(BaseModel):
    """Every live version of one author's review of one object, newest first."""
    items: list[ReviewResponse]


class MyReviewResponse(BaseModel):
    """The viewer's current review of an object, and whether they may write another."""
    review: ReviewResponse | None = None
    versions_count: int = 0
    can_review: bool = True  # no current review, or DEAFENING (re-review)
    can_rereview: bool = False
