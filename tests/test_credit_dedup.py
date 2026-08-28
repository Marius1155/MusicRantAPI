"""A MusicBrainz artist credit may name the same artist twice (7,854 credits do).

Inserting such a credit as-is violates (project_id, artist_id) / (song_id, artist_id) and
kills the whole derivation transaction. Because projects are written last, that stranded the
already-committed songs on no album — the cause of 103,426 orphan songs across 12,417 albums.
"""
from app.imports.musicbrainz.importers import _dedupe_ordered


def test_keeps_first_occurrence_and_order():
    # the real failure: artist 145135 credited at positions 1 and 2 of one release group
    assert _dedupe_ordered([145135, 145135, 3859450]) == [145135, 3859450]


def test_leaves_a_clean_credit_untouched():
    assert _dedupe_ordered([7, 8, 9]) == [7, 8, 9]


def test_order_is_credit_order_not_sorted():
    assert _dedupe_ordered([9, 7, 9, 8]) == [9, 7, 8]


def test_empty_credit():
    assert _dedupe_ordered([]) == []


def test_positions_stay_contiguous_after_dedup():
    """Renumbering matters: (project_id, position) is unique too, so gaps or repeats break."""
    positions = [p for p, _ in enumerate(_dedupe_ordered([5, 5, 5, 6]), start=1)]
    assert positions == [1, 2]

