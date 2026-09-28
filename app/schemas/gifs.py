"""Saved GIFs and GIF lists."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class SaveGifRequest(BaseModel):
    giphy_id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=500)
    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    # None = just save (lists untouched); a list (even []) = exactly these lists.
    list_ids: list[int] | None = None

    @field_validator("url")
    @classmethod
    def _giphy_only(cls, v: str) -> str:
        # Only Giphy's own media hosts: this is a favourites list, not a way to store any URL.
        host = v.split("://", 1)[-1].split("/", 1)[0].lower()
        if not (v.startswith("https://") and (host == "giphy.com" or host.endswith(".giphy.com"))):
            raise ValueError("Only GIPHY GIFs can be saved.")
        return v


class SetGifListsRequest(BaseModel):
    list_ids: list[int] = Field(max_length=50)


class SavedGifResponse(BaseModel):
    id: int
    giphy_id: str
    url: str
    width: int
    height: int
    list_ids: list[int] = []


class SavedGifsResponse(BaseModel):
    items: list[SavedGifResponse]
    next_cursor: int | None = None


class GifListRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("A list needs a name.")
        return v


class GifListResponse(BaseModel):
    id: int
    name: str
    count: int = 0
    # a few of its GIFs, newest first, for the list's cover
    preview_urls: list[str] = []


class GifListsResponse(BaseModel):
    items: list[GifListResponse]
