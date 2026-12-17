"""Detail responses for the seven catalog detail views.

Each *Core holds the entity's scalar columns (from_attributes), so the service can do
`Core.model_validate(orm_obj)` and the *DetailResponse adds the nested/related pieces.
"""
from __future__ import annotations

from pydantic import BaseModel

from app.models.event import EventType
from app.models.music import ProjectType
from app.schemas.common import (
    ArtistCredit,
    ProjectSummary,
    ArtistRef,
    CategoryRatingOut,
    Colors12,
    CoverRef,
    EventRef,
    EventSeriesRef,
    GenreRef,
    ProjectRef,
    ReviewDistribution,
    SongSummary,
)


# Project

class ProjectCore(ReviewDistribution):
    model_config = {"from_attributes": True}
    id: int
    title: str
    length: int
    project_type: ProjectType
    release_date: str
    record_label: str | None
    number_of_songs: int
    expected_track_count: int | None
    popularity_score: float
    is_featured: bool
    featured_message: str
    spotify: str | None
    apple_music: str | None
    youtube_music: str | None
    tidal: str | None
    deezer: str | None
    soundcloud: str | None
    bandcamp: str | None


class ProjectSongItem(SongSummary):
    position: int
    disc_number: int


class ProjectDetailResponse(ProjectCore):
    genres: list[GenreRef] = []
    artists: list[ArtistCredit] = []
    songs: list[ProjectSongItem] = []
    covers: list[CoverRef] = []
    categories: list[CategoryRatingOut] = []
    # False until the lazy cover job has run for this album at least once. It separates
    # "artwork is still on its way" from "we looked and there is none", which the client
    # needs before it can promise a cover is coming or let anyone submit one.
    cover_lookup_done: bool = False


# Song

class SongCore(ReviewDistribution):
    model_config = {"from_attributes": True}
    id: int
    title: str
    length: int
    preview: str | None
    release_date: str
    is_out: bool
    popularity_score: float


class SongDetailResponse(SongCore):
    """A song's own page. It has no artwork of its own, so it borrows the cover of the project
    it's best known from — that's also where its colors come from."""
    spotify: str | None = None
    apple_music: str | None = None
    youtube_music: str | None = None
    tidal: str | None = None
    deezer: str | None = None
    soundcloud: str | None = None
    bandcamp: str | None = None
    artists: list[ArtistCredit] = []
    genres: list[GenreRef] = []
    cover: CoverRef | None = None
    projects: list["ProjectSummary"] = []
    categories: list[CategoryRatingOut] = []
    # Other recordings of the same MusicBrainz work: live takes, edits, remixes and covers.
    # Embedded (capped) rather than fetched separately, like `projects`, so the page needs no
    # second round trip and the client can hide the section when the list is empty. The full
    # set is paginated at GET /songs/{id}/versions.
    alternative_versions: list["SongSummary"] = []


# Genre

class GenreDetailResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    title: str
    is_featured: bool = False
    featured_message: str = ""


# Music video

class MusicVideoCore(ReviewDistribution, Colors12):
    model_config = {"from_attributes": True}
    id: int
    title: str
    release_date: str
    length: int
    number_of_songs: int
    youtube_id: str | None
    youtube: str
    thumbnail: str | None
    popularity_score: float
    is_featured: bool
    featured_message: str


class MusicVideoDetailResponse(MusicVideoCore):
    songs: list[SongSummary] = []
    categories: list[CategoryRatingOut] = []


# Performance

class PerformanceCore(ReviewDistribution, Colors12):
    model_config = {"from_attributes": True}
    id: int
    title: str
    release_date: str
    length: int
    number_of_songs: int
    youtube_id: str | None
    youtube: str
    thumbnail: str | None
    event_id: int | None
    popularity_score: float
    is_featured: bool
    featured_message: str


class PerformanceDetailResponse(PerformanceCore):
    performers: list[ArtistRef] = []
    event: EventRef | None = None
    songs: list[SongSummary] = []
    categories: list[CategoryRatingOut] = []


# Event

class EventCore(ReviewDistribution, Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    event_type: EventType
    date: str | None
    location: str | None
    picture: str | None
    is_one_time: bool
    series_id: int | None
    popularity_score: int
    is_featured: bool
    featured_message: str


class EventDetailResponse(EventCore):
    series: EventSeriesRef | None = None
    categories: list[CategoryRatingOut] = []


# Event series (not reviewable: star_average only, no distribution)

class EventSeriesDetailResponse(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    series_type: EventType
    description: str
    picture: str | None
    star_average: float
    popularity_score: float
    is_featured: bool
    featured_message: str


# Artist (not reviewable: aggregate star averages only, no distribution)

class ArtistCore(Colors12):
    model_config = {"from_attributes": True}
    id: int
    name: str
    picture: str
    bio: str
    pronouns: str
    birthdate: str | None
    origin: str
    gender: str | None
    wikipedia: str | None
    star_average: float
    projects_star_average: float
    songs_star_average: float
    music_videos_star_average: float
    performances_star_average: float
    covers_star_average: float
    popularity_score: float
    is_featured: bool
    featured_message: str
    website: str | None
    facebook: str | None
    instagram: str | None
    twitter: str | None
    tiktok: str | None
    youtube_channel: str | None
    spotify: str | None
    apple_music: str | None
    youtube_music: str | None
    tidal: str | None
    deezer: str | None
    soundcloud: str | None
    bandcamp: str | None


class ArtistDetailResponse(ArtistCore):
    genres: list[GenreRef] = []


# Cover

class CoverDetailResponse(ReviewDistribution, Colors12):
    model_config = {"from_attributes": True}
    id: int
    image: str
    position: int
    popularity_score: int
    is_featured: bool
    featured_message: str
    project: ProjectRef | None = None
    categories: list[CategoryRatingOut] = []


# User state (authed, private)

class ReviewStateResponse(BaseModel):
    has_reviewed: bool
    review_id: int | None = None
    stars: float | None = None
