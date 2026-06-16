import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum as SQLEnum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import AdaptiveColorsMixin, SearchableMixin


class EventType(str, enum.Enum):
    AWARD_SHOW = "AWARD_SHOW"
    TOUR = "TOUR"
    FESTIVAL = "FESTIVAL"
    TV_APPEARANCE = "TV_SHOW"
    LIVE_SESSION = "LIVE_SESSION"
    RESIDENCY = "RESIDENCY"
    OTHER = "OTHER"


class EventSeries(SearchableMixin, AdaptiveColorsMixin, Base):
    __tablename__ = "event_series"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    series_type: Mapped[EventType] = mapped_column(
        SQLEnum(EventType, name="eventtype"), index=True, default=EventType.OTHER
    )
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    picture: Mapped[str | None] = mapped_column(String(500))
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    # Series aren't reviewed directly; this is recomputed (Reddit-hot) from reviews on
    # their events in the async roll-up (workers.rating_tasks). See app.services.popularity.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")
    picture_is_confirmed: Mapped[bool] = mapped_column(default=False)

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Event(SearchableMixin, AdaptiveColorsMixin, Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_type: Mapped[EventType] = mapped_column(
        SQLEnum(EventType, name="eventtype"), index=True, default=EventType.OTHER
    )
    series_id: Mapped[int | None] = mapped_column(ForeignKey("event_series.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(255), index=True)
    date: Mapped[str | None] = mapped_column(String(10))  # ISO date string
    picture: Mapped[str | None] = mapped_column(String(500))
    location: Mapped[str | None] = mapped_column(String(255))
    is_one_time: Mapped[bool] = mapped_column(default=False)
    picture_is_confirmed: Mapped[bool] = mapped_column(default=False)

    # Denormalized review distribution
    reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    # Reddit-hot: log10(reviews_count) + a "last reviewed" time term, recomputed in-tx on
    # every review post/delete (services.ratings). See app.services.popularity.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
