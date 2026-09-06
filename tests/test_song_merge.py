"""Merging two song rows into one (admin-approved).

The pieces that must not regress: a user who reviewed both songs must not be counted twice,
the winner's aggregates must be rebuilt from what survives, and a merged-away recording must
never be recreated by the next dump sync.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from app.services import song_merge
from app.services.ratings import bucket_suffix


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def mappings(self):
        return self

    def scalar_one_or_none(self):
        return self._rows[0][0] if self._rows else None


class _Capture:
    """Records statements; returns canned rows for selects, in order."""

    def __init__(self, selects=()):
        self.selects = list(selects)
        self.stmts = []
        self.added = []

    async def execute(self, stmt, *a, **kw):
        self.stmts.append(stmt)
        return _Result(self.selects.pop(0) if self.selects else [])

    async def scalar(self, stmt):
        return self.selects.pop(0) if self.selects else None

    def add(self, obj):
        self.added.append(obj)


NOW = datetime(2026, 8, 25, tzinfo=timezone.utc)


def _double_reviews(rows):
    db = _Capture(selects=[rows])
    n = asyncio.run(song_merge._resolve_double_reviews(db, 1))
    return n, db


def test_one_user_reviewing_both_songs_keeps_only_their_newest():
    """Otherwise the histogram counts that person twice and the average is wrong."""
    rows = [
        (11, 7, NOW),                      # user 7, newest
        (12, 7, NOW - timedelta(days=5)),  # user 7, older -> superseded
        (13, 9, NOW),                      # user 9, only review
    ]
    superseded, _ = _double_reviews(rows)
    assert superseded == 1


def test_distinct_users_are_all_kept():
    rows = [(11, 7, NOW), (12, 8, NOW), (13, 9, NOW)]
    superseded, _ = _double_reviews(rows)
    assert superseded == 0


def test_three_reviews_by_one_user_leave_exactly_one_latest():
    rows = [
        (11, 7, NOW),
        (12, 7, NOW - timedelta(days=1)),
        (13, 7, NOW - timedelta(days=2)),
    ]
    superseded, _ = _double_reviews(rows)
    assert superseded == 2


def test_no_reviews_supersedes_nothing():
    superseded, db = _double_reviews([])
    assert superseded == 0
    assert not db.stmts[1:]  # no UPDATE issued


# --- the recount ----------------------------------------------------------

def _recount(stars_rows):
    db = _Capture(selects=[stars_rows])
    asyncio.run(song_merge._recount_song(db, 1))
    # The recount also refreshes the song's link rows (services.popularity.propagate_popularity),
    # so pick the songs UPDATE rather than assuming it is the last statement.
    song_update = next(s for s in reversed(db.stmts) if s.table.name == "songs")
    return song_update.compile().params


def test_recount_rebuilds_the_histogram_from_surviving_reviews():
    params = _recount([(4.0, NOW), (5.0, NOW), (4.0, NOW)])
    assert params["reviews_count"] == 3
    assert params[f"reviews_count_{bucket_suffix(4.0)}"] == 2
    assert params[f"reviews_count_{bucket_suffix(5.0)}"] == 1


def test_recount_average_is_the_weighted_mean():
    params = _recount([(4.0, NOW), (5.0, NOW)])
    assert params["star_average"] == 4.5


def test_recount_of_an_unreviewed_song_zeroes_everything():
    params = _recount([])
    assert params["reviews_count"] == 0
    assert params["star_average"] == 0.0
    assert params["popularity_score"] == 0.0
    assert params["last_reviewed_at"] is None


def test_recount_keeps_the_most_recent_review_date():
    older, newer = NOW - timedelta(days=30), NOW
    params = _recount([(3.0, older), (5.0, newer)])
    assert params["last_reviewed_at"] == newer
