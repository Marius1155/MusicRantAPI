"""MusicBrainz placeholder track titles must not become songs.

Kim Petras' "Detour" imported with five [untitled] rows interleaved between the real tracks.
Two separate bugs caused it, and both are pinned here.
"""
from app.imports.musicbrainz.constants import INVALID_TRACK_TITLES


def test_the_placeholders_that_actually_leaked_are_filtered():
    # [untitled] alone accounted for 56,774 songs in production because it was missing here.
    for title in ("[untitled]", "[data track]", "[unknown]", "[silence]"):
        assert title in INVALID_TRACK_TITLES, title


def test_matching_is_done_lowercase():
    # "[Untitled]" existed 182 times, so the comparison has to be case-insensitive; every
    # entry is stored lowercase and callers lower() the incoming name.
    for t in INVALID_TRACK_TITLES:
        assert t == t.lower()


def test_descriptive_bracketed_titles_are_left_alone():
    """[applause], [encore break] and [locked groove] are real content on live albums and
    vinyl. Removing them is a product decision, not a data-quality fix, so the filter must
    not quietly grow to include them."""
    for title in ("[applause]", "[encore break]", "[intro]", "[locked groove]",
                  "[conversation]", "[blank]"):
        assert title not in INVALID_TRACK_TITLES, title


def test_a_real_title_is_never_filtered():
    for title in ("detour", "dtla", "[sic]", "untitled"):
        assert title not in INVALID_TRACK_TITLES, title
