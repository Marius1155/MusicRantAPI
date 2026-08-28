from datetime import datetime

from pydantic import BaseModel, Field


class MergeRequestCreate(BaseModel):
    """"This song is the same as that one." The pair is ordered by the server, not the client:
    the winner is chosen by placement count so reruns and user reports agree."""
    other_song_id: int
    note: str = Field("", max_length=500)


class SongBrief(BaseModel):
    """Enough for an admin to judge the pair without opening two detail views."""
    model_config = {"from_attributes": True}
    id: int
    title: str
    length: int
    isrc: str | None = None
    musicbrainz_id: str | None = None
    artists: list[str] = []
    projects: list[str] = []
    reviews_count: int = 0


class MergeRequestResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    winner_song_id: int
    loser_song_id: int
    status: str
    source: str
    note: str
    requested_by_id: int | None = None
    reviewed_by_id: int | None = None
    reviewed_at: datetime | None = None
    date_created: datetime


class PendingMergeItem(MergeRequestResponse):
    """A queue row with both songs inlined, so review needs no extra lookups."""
    winner: SongBrief | None = None
    loser: SongBrief | None = None


class PendingMergesResponse(BaseModel):
    items: list[PendingMergeItem]
    total: int
    limit: int
    offset: int


class BulkApproveRequest(BaseModel):
    """Bulk approval is capped and filtered on purpose - the detector queues far more rows
    than anyone can click through, but an unbounded 'approve everything' is how a bad
    detection rule becomes irreversible data loss."""
    limit: int = Field(100, ge=1, le=1000)
    source: str = "detected"
    artist_id: int | None = None


class BulkApproveResponse(BaseModel):
    approved: int
    failed: int
    remaining: int
