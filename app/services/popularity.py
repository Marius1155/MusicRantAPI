"""Reddit-hot popularity scoring, shared by posts/reviews and the reviewable catalog.

Two shapes, both on the same epoch + time scale so every score is comparable:
  - a post/review's score = its live weighted interaction count + a creation-time term;
  - a catalog object's (or artist's / series') score = its review count + a "last reviewed"
    time term, so heavily- and recently-reviewed things rank high and the value is fully
    recomputable on each review post or delete (no monotonic drift, no rescan of history).

Object/artist/series scores are recomputed in `services.ratings` (in-tx, reviewable
objects) and `workers.rating_tasks` (async roll-up, artists + event series).
"""
from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy import func

from app.core.config import settings

# Reddit's epoch + time scale: ~45000s of age is worth one log10 point, i.e. a fresh
# review counts ~10x a day-old one.
_EPOCH = 1134028003
_SCALE = 45000.0


def review_term(reviewed_at: datetime) -> float:
    """The Reddit-hot time contribution of an event at `reviewed_at`."""
    return (reviewed_at.timestamp() - _EPOCH) / _SCALE


def weighted_interactions(likes: int, reposts: int, comments: int) -> float:
    """Engagement count with comments worth more than reposts, reposts more than likes."""
    return (
        settings.POPULARITY_WEIGHT_LIKE * likes
        + settings.POPULARITY_WEIGHT_REPOST * reposts
        + settings.POPULARITY_WEIGHT_COMMENT * comments
    )


def hot_score(interactions: float, created_at: datetime) -> float:
    """Reddit-hot score: count in log10 space plus a time term, so newer and more-engaged
    content ranks higher. With zero engagement the log term is 0, leaving just the time
    term (a fresh post still ranks)."""
    return math.log10(max(interactions, 1.0)) + review_term(created_at)


def review_hot_score(review) -> float:
    """hot_score for a Review row from its denormalized interaction counts."""
    return hot_score(
        weighted_interactions(review.likes_count, review.reposts_count, review.comments_count),
        review.date_created,
    )


def review_hot_score_sql(**counters):
    """review_hot_score as a SQL expression, so a counter bump and the rescore it implies
    happen in one atomic UPDATE. Pass the new value for whichever counter is changing
    (e.g. likes_count=Review.likes_count + 1); the rest read from the row being updated."""
    from app.models.social import Review

    likes = counters.get("likes_count", Review.likes_count)
    reposts = counters.get("reposts_count", Review.reposts_count)
    comments = counters.get("comments_count", Review.comments_count)
    weighted = (
        settings.POPULARITY_WEIGHT_LIKE * likes
        + settings.POPULARITY_WEIGHT_REPOST * reposts
        + settings.POPULARITY_WEIGHT_COMMENT * comments
    )
    # Postgres log() with one argument is base 10, matching math.log10 above.
    return func.log(func.greatest(weighted, 1.0)) + (
        func.extract("epoch", Review.date_created) - _EPOCH
    ) / _SCALE


def object_popularity_sql(reviews_count, last_reviewed_at):
    """object_popularity as a SQL expression, so a histogram bump and the rescore it implies
    happen in one atomic UPDATE (mirrors review_hot_score/review_hot_score_sql above).

    Pass the *new* count expression and the last_reviewed_at the row will end up with.
    """
    from sqlalchemy import case, or_

    return case(
        (or_(reviews_count <= 0, last_reviewed_at.is_(None)), 0.0),
        else_=func.log(func.greatest(reviews_count, 1.0))
        + (func.extract("epoch", last_reviewed_at) - _EPOCH) / _SCALE,
    )


def object_popularity(reviews_count: int, last_reviewed_at: datetime | None) -> float:
    """Reddit-hot score for a reviewable entity: its review count plus the recency of its
    most recent review. Zero with no reviews (so unreviewed objects don't surface on the
    bare time term). Recomputed on every review post/delete -> fully reversible."""
    if reviews_count <= 0 or last_reviewed_at is None:
        return 0.0
    return hot_score(reviews_count, last_reviewed_at)
