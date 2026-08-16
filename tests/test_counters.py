"""Denormalized counters must move in SQL, never as a Python read-modify-write.

These assert on the emitted statement rather than a live DB (same fake-session approach as
test_subscriptions_webhook). The regression they guard against is someone reintroducing
`row.count += 1`, which silently loses concurrent increments.
"""
import asyncio

from sqlalchemy.dialects import postgresql

from app.core.config import settings
from app.models.social import Review
from app.services.counters import bump_follow_counts, bump_review_counter


class _Capture:
    """Stands in for AsyncSession, recording statements instead of executing them."""

    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)


def _sql(stmt) -> str:
    return str(
        stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).replace("\n", " ")


def _run(coro_factory) -> list[str]:
    db = _Capture()
    asyncio.run(coro_factory(db))
    return [_sql(s) for s in db.stmts]


def test_increment_is_relative_to_the_column_not_a_literal():
    sql = _run(lambda db: bump_review_counter(db, 7, Review.likes_count, 1))[0]
    assert "likes_count=(reviews.likes_count + 1)" in sql
    assert "WHERE reviews.id = 7" in sql


def test_decrement_is_floored_at_zero():
    sql = _run(lambda db: bump_review_counter(db, 7, Review.likes_count, -1))[0]
    assert "likes_count=greatest(reviews.likes_count + -1, 0)" in sql


def test_scored_counter_rescores_popularity_in_the_same_statement():
    sql = _run(lambda db: bump_review_counter(db, 7, Review.comments_count, 1))[0]
    assert "popularity_score=" in sql
    # the score must be computed from the NEW count, not the row's stale value
    assert "(reviews.comments_count + 1)" in sql.split("popularity_score=")[1]


def test_unscored_counter_leaves_popularity_alone():
    sql = _run(lambda db: bump_review_counter(db, 7, Review.bookmarks_count, 1))[0]
    assert "bookmarks_count=(reviews.bookmarks_count + 1)" in sql
    assert "popularity_score" not in sql


def test_popularity_sql_uses_the_configured_weights():
    # Guards the Python/SQL pair in popularity.py against drifting apart.
    sql = _run(lambda db: bump_review_counter(db, 7, Review.likes_count, 1))[0]
    score = sql.split("popularity_score=")[1]
    for weight in (
        settings.POPULARITY_WEIGHT_LIKE,
        settings.POPULARITY_WEIGHT_REPOST,
        settings.POPULARITY_WEIGHT_COMMENT,
    ):
        assert f"{weight} *" in score


def test_follow_counts_update_both_sides():
    stmts = _run(lambda db: bump_follow_counts(db, 5, 3, 1))
    joined = " ".join(stmts)
    assert "following_count=(users.following_count + 1)" in joined
    assert "followers_count=(users.followers_count + 1)" in joined


def test_follow_counts_lock_rows_in_user_id_order():
    # Deadlock guard: blocking unfollows both directions in one transaction, so the row
    # locks must be taken in the same order no matter which way the edge points.
    forward = _run(lambda db: bump_follow_counts(db, 5, 3, 1))
    backward = _run(lambda db: bump_follow_counts(db, 3, 5, 1))
    order = lambda stmts: [s.split("WHERE users.id = ")[1] for s in stmts]
    assert order(forward) == order(backward) == ["3", "5"]


def test_unfollow_floors_both_sides():
    joined = " ".join(_run(lambda db: bump_follow_counts(db, 5, 3, -1)))
    assert "following_count=greatest(users.following_count + -1, 0)" in joined
    assert "followers_count=greatest(users.followers_count + -1, 0)" in joined
