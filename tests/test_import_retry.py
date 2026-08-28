"""Only genuinely transient failures should be retried.

A deadlock against a concurrent shard is worth another attempt; a constraint violation or a
bad value will fail identically every time, so retrying it only delays the recording that
makes the lost albums findable.
"""
from sqlalchemy import exc as sa_exc

from app.imports.musicbrainz.derive import _PROJECT_TX_ATTEMPTS, _is_transient


class _Orig(Exception):
    def __init__(self, sqlstate):
        self.sqlstate = sqlstate


def _wrap(cls, sqlstate=None):
    return cls("stmt", {}, _Orig(sqlstate))


def test_deadlock_is_retried():
    assert _is_transient(_wrap(sa_exc.DBAPIError, "40P01"))


def test_serialization_failure_is_retried():
    assert _is_transient(_wrap(sa_exc.DBAPIError, "40001"))


def test_lock_not_available_is_retried():
    assert _is_transient(_wrap(sa_exc.DBAPIError, "55P03"))


def test_a_dropped_connection_is_retried():
    """The write may never have reached the server."""
    assert _is_transient(_wrap(sa_exc.OperationalError))


def test_constraint_violation_is_not_retried():
    """The duplicate-artist bug: identical failure on every attempt, so record it instead."""
    assert not _is_transient(_wrap(sa_exc.IntegrityError, "23505"))


def test_bad_value_is_not_retried():
    """The int32 overflow / over-long title: same, deterministic."""
    assert not _is_transient(_wrap(sa_exc.DataError, "22003"))


def test_plain_error_is_not_retried():
    assert not _is_transient(ValueError("boom"))


def test_retry_budget_is_finite():
    assert 1 < _PROJECT_TX_ATTEMPTS <= 5
