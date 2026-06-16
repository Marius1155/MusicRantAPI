"""Pure unit tests for the recomputable catalog popularity score and the browse
round-robin interleave. No DB/Redis, matching the other suites' style."""
from datetime import datetime, timedelta, timezone

from app.api.browse import interleave_round_robin
from app.services.popularity import hot_score, object_popularity

NOW = datetime(2026, 6, 16, tzinfo=timezone.utc)


# Catalog popularity (Reddit-hot from review count + recency)

def test_object_popularity_zero_without_reviews():
    assert object_popularity(0, NOW) == 0.0
    assert object_popularity(-1, NOW) == 0.0
    assert object_popularity(5, None) == 0.0


def test_object_popularity_matches_hot_score_when_reviewed():
    assert object_popularity(7, NOW) == hot_score(7, NOW)


def test_object_popularity_rises_with_review_count():
    assert object_popularity(100, NOW) > object_popularity(2, NOW)


def test_object_popularity_rises_with_recency():
    older = NOW - timedelta(days=10)
    assert object_popularity(5, NOW) > object_popularity(5, older)


# Browse interleave (diversity quota)

def test_interleave_round_robins_across_types():
    per_type = {"a": [1, 2, 3], "b": [10, 20, 30], "c": [100, 200]}
    out = interleave_round_robin(per_type, ["a", "b", "c"], limit=8)
    assert out == [
        ("a", 1), ("b", 10), ("c", 100),
        ("a", 2), ("b", 20), ("c", 200),
        ("a", 3), ("b", 30),
    ]


def test_interleave_respects_limit():
    per_type = {"a": [1, 2, 3], "b": [10, 20, 30]}
    out = interleave_round_robin(per_type, ["a", "b"], limit=3)
    assert out == [("a", 1), ("b", 10), ("a", 2)]


def test_interleave_drains_when_some_types_empty():
    per_type = {"a": [1], "b": [], "c": [100, 200, 300]}
    out = interleave_round_robin(per_type, ["a", "b", "c"], limit=10)
    assert out == [("a", 1), ("c", 100), ("c", 200), ("c", 300)]
