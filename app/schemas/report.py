from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.social import ReportStatus


class ReportCreateRequest(BaseModel):
    content_type: str
    object_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)


class ReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int          # reporter
    content_type: str
    object_id: int
    reason: str
    status: ReportStatus
    resolved_by_id: int | None
    created_at: datetime
    resolved_at: datetime | None


class ReportListResponse(BaseModel):
    items: list[ReportResponse]
    total: int
    limit: int
    offset: int
