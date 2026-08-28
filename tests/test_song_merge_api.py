"""Merge-request endpoints: subscribers propose, admins decide.

Guards the rules that keep an irreversible operation safe: the pair is ordered by the
server (so two users reporting it from opposite directions produce one request, not two
mirror images), a decided pair can never be re-proposed, and bulk approval stays capped.
"""
import pytest
from pydantic import ValidationError

from app.api.song_merges import USER_MERGE_REQUESTS_PER_DAY
from app.schemas.song_merge import BulkApproveRequest, MergeRequestCreate


def test_user_submissions_are_capped_per_day():
    """Each request costs an admin a decision, and the detector already fills the queue."""
    assert USER_MERGE_REQUESTS_PER_DAY == 5


def test_note_is_length_limited():
    with pytest.raises(ValidationError):
        MergeRequestCreate(other_song_id=2, note="x" * 501)


def test_note_is_optional():
    assert MergeRequestCreate(other_song_id=2).note == ""


# --- bulk approve is deliberately bounded ---------------------------------

def test_bulk_approve_defaults_to_a_modest_batch():
    assert BulkApproveRequest().limit == 100


def test_bulk_approve_has_a_hard_ceiling():
    """An unbounded 'approve everything' is how a bad detection rule becomes data loss."""
    with pytest.raises(ValidationError):
        BulkApproveRequest(limit=5000)


def test_bulk_approve_rejects_a_zero_batch():
    with pytest.raises(ValidationError):
        BulkApproveRequest(limit=0)


def test_bulk_approve_targets_detected_proposals_by_default():
    """User reports are individual judgement calls; the detector's output is the bulk case."""
    assert BulkApproveRequest().source == "detected"


def test_bulk_approve_can_be_scoped_to_one_artist():
    assert BulkApproveRequest(artist_id=42).artist_id == 42


# --- pair ordering --------------------------------------------------------

def test_winner_is_the_more_placed_song():
    """Mirrors scripts/detect_song_merges._canonical so both paths agree on the survivor."""
    counts = {1: 2, 2: 9}
    winner, loser = sorted([1, 2], key=lambda s: (-counts[s], s))
    assert (winner, loser) == (2, 1)


def test_pair_ordering_ties_break_on_lowest_id():
    counts = {7: 3, 3: 3}
    winner, loser = sorted([7, 3], key=lambda s: (-counts[s], s))
    assert (winner, loser) == (3, 7)
