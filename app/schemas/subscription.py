from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.user import SubscriptionStatus, SubscriptionTier


class CompGrantRequest(BaseModel):
    """Admin grant of free premium. lifetime=True ignores expires_at (indefinite)."""
    tier: Literal["basic", "pro"] = "pro"  # DEAFENING by default
    lifetime: bool = False
    expires_at: datetime | None = None
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_window(self) -> "CompGrantRequest":
        if self.lifetime:
            self.expires_at = None
            return self
        if self.expires_at is None:
            raise ValueError("expires_at is required unless lifetime=true.")
        if self.expires_at.tzinfo is None:
            self.expires_at = self.expires_at.replace(tzinfo=timezone.utc)
        if self.expires_at <= datetime.now(timezone.utc):
            raise ValueError("expires_at must be in the future.")
        return self


class SubscriptionStateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int = Field(validation_alias="id")
    subscription_tier: SubscriptionTier
    subscription_status: SubscriptionStatus
    is_founder: bool
    subscription_expires_at: datetime | None
    comped_by_id: int | None
