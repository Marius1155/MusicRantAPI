from pydantic import BaseModel

from app.models.media import CoverStatus
from app.schemas.profile import UploadSignatureResponse


class CoverUploadUrlResponse(UploadSignatureResponse):
    """Signed Cloudinary params + the token to echo back when confirming the upload."""
    token: str


class ConfirmCoverRequest(BaseModel):
    token: str


class CoverResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    content_type: str
    object_id: int
    image: str
    status: CoverStatus
    position: int
    added_by_id: int | None

    primary_color_light: str
    primary_color_dark: str
    secondary_color_light: str
    secondary_color_dark: str
    primary_color_light_text: str
    primary_color_light_star: str
    primary_color_dark_text: str
    primary_color_dark_star: str
    secondary_color_light_text: str
    secondary_color_light_star: str
    secondary_color_dark_text: str
    secondary_color_dark_star: str


class PendingCoversResponse(BaseModel):
    items: list[CoverResponse]
    total: int
    limit: int
    offset: int
