from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class UserAffinity(Base):
    """How much user_a engages with user_b (directed EMA). Powers the network-likes feed
    bucket (a user's top-20 most-interacted accounts) and the ranking affinity multiplier.
    Updated in the interaction tx: score = (1-alpha)*old + alpha*weight, with
    like=1 / repost=3 / comment=4."""

    __tablename__ = "user_affinity"
    __table_args__ = (
        UniqueConstraint("user_a", "user_b", name="uq_user_affinity_pair"),
        Index("ix_user_affinity_a_score", "user_a", "score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_a: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    user_b: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ArtistAffinity(Base):
    """How much user_id likes artist_id, for the discovery feed bucket (top-20 artist
    tastes -> similar artists -> their hot reviews). Recomputed off-request after the
    user reviews the artist's music:
        (avg_rating/5) * log(1+review_count)/log(1+catalog_size) * exp(-0.005*days_since).
    """

    __tablename__ = "artist_affinity"
    __table_args__ = (
        UniqueConstraint("user_id", "artist_id", name="uq_artist_affinity_pair"),
        Index("ix_artist_affinity_user_score", "user_id", "score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float, default=0.0)
    review_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
