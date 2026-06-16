from pydantic import BaseModel

from app.schemas.review import ReviewResponse


class FeedResponse(BaseModel):
    items: list[ReviewResponse]
    # offset of the next page, or null at the end of the feed
    next_cursor: int | None = None
    # bumped each (re)generation; lets the client detect a feed that regenerated mid-scroll
    version: int


class FollowingFeedResponse(BaseModel):
    items: list[ReviewResponse]
    # id of the last item; pass back as ?cursor= for the next page. Null at the end.
    next_cursor: int | None = None
