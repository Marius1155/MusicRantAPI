from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.social import NotificationType
from app.models.user import SubscriptionTier


class NotificationActor(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None = None
    profile_picture: str | None = None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    type: NotificationType
    target_review_id: int | None = None
    count: int
    recent_actor_ids: list[int]
    actors: list[NotificationActor] = []
    is_read: bool
    created_at: datetime
    updated_at: datetime


class NotificationFeedResponse(BaseModel):
    items: list[NotificationResponse]
    total: int
    limit: int
    offset: int


class UnreadCountResponse(BaseModel):
    unread: int


class MarkReadRequest(BaseModel):
    ids: list[int] | None = Field(default=None, max_length=500)  # None -> mark all read


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE


class RelationshipListResponse(BaseModel):
    items: list[UserSummary]
