"""Shared response schemas for the catalog detail/list endpoints.

Conventions:
- *Ref / *Summary: light card shapes used inside lists (rating = count + average only).
- *Core: the scalar columns of an entity (from_attributes), composed into *Detail.
- ReviewDistribution: the full per-star breakdown, only on detail responses.
- Colors12: the 12 adaptive UI colors (matches AdaptiveColorsMixin / Cover).
"""
from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

from app.models.event import EventType
from app.models.music import ProjectType

T = TypeVar("T")


class Paginated(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class Colors12(BaseModel):
    """The 12 adaptive colors. Maps straight off any AdaptiveColors model / Cover."""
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


class CategoryRatingOut(BaseModel):
    """Aggregate of a single sub-rating category (topic) for an object."""
    topic: str
    star_average: float
    count: int


class ReviewDistribution(BaseModel):
    """Full per-star breakdown; present on reviewable detail responses."""
    reviews_count: int
    reviews_count_0_5: int
    reviews_count_1: int
    reviews_count_1_5: int
    reviews_count_2: int
    reviews_count_2_5: int
    reviews_count_3: int
    reviews_count_3_5: int
    reviews_count_4: int
    reviews_count_4_5: int
    reviews_count_5: int
    star_average: float


# Light refs

class GenreRef(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    title: str


class ArtistRef(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    name: str


class ArtistCredit(BaseModel):
    """An artist plus its credited position on a song/project."""
    id: int
    name: str
    position: int


class EventRef(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    name: str
    date: str | None


class EventSeriesRef(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    star_average: float
    picture: str | None


class CoverRef(Colors12):
    """A cover card: image + colors + its own rating."""
    model_config = {"from_attributes": True}
    id: int
    image: str
    position: int
    reviews_count: int
    star_average: float


class ProjectRef(BaseModel):
    """A project named on a cover detail: title, date, and its artists."""
    id: int
    title: str
    release_date: str
    artists: list[ArtistRef] = []


class OrderingObject(BaseModel):
    """The catalog object an ordering item points at, resolved for display: a title, an
    optional image (cover/thumbnail/picture), and the credited artists for music types
    (empty for events/series/artists, whose name alone is enough)."""
    title: str
    image: str | None = None
    artists: list[ArtistRef] = []
    project_id: int | None = None  # for songs (no detail view): the project to open on tap
    # The object's own palette, so a card referencing it can be tinted with its colors
    # instead of a flat gray. Null when the source has no extracted palette yet.
    colors: Colors12 | None = None


# Card summaries (list items)

class SongSummary(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    title: str
    length: int
    preview: str | None
    release_date: str
    is_out: bool
    reviews_count: int
    star_average: float
    artists: list[ArtistCredit] = []
    top_genre: GenreRef | None = None
    # The project (most songs) this song appears on; songs have no detail view, so the
    # client opens this project instead. None only if the song has no project link.
    project_id: int | None = None
    cover: CoverRef | None = None


class ProjectSummary(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    title: str
    project_type: ProjectType
    release_date: str
    reviews_count: int
    star_average: float
    popularity_score: float
    artists: list[ArtistRef] = []
    cover: CoverRef | None = None


class ArtistSummary(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    picture: str
    star_average: float
    popularity_score: float


class MusicVideoSummary(Colors12):
    model_config = {"from_attributes": True}
    id: int
    title: str
    release_date: str
    length: int
    number_of_songs: int
    thumbnail: str | None
    reviews_count: int
    star_average: float
    popularity_score: float


class PerformanceSummary(Colors12):
    model_config = {"from_attributes": True}
    id: int
    title: str
    release_date: str
    length: int
    number_of_songs: int
    thumbnail: str | None
    event_id: int | None
    reviews_count: int
    star_average: float
    popularity_score: float


class EventSummary(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    event_type: EventType
    date: str | None
    location: str | None
    picture: str | None
    is_one_time: bool
    series_id: int | None
    reviews_count: int
    star_average: float
    popularity_score: float


class EventSeriesSummary(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    series_type: EventType
    picture: str | None
    star_average: float
    popularity_score: float
