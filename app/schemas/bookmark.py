from pydantic import BaseModel, Field

from app.schemas.review import ReviewResponse


class BookmarkRequest(BaseModel):
    # None = just save (leave folders); a list (incl []) = set exact folder membership
    category_ids: list[int] | None = Field(default=None, max_length=50)


class BookmarkStateResponse(BaseModel):
    review_id: int
    category_ids: list[int]


class CategoryCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class CategoryRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class CategoryResponse(BaseModel):
    id: int
    name: str
    item_count: int


class CategoryListResponse(BaseModel):
    items: list[CategoryResponse]


class BookmarkFeedResponse(BaseModel):
    items: list[ReviewResponse]
    total: int
    limit: int
    offset: int
