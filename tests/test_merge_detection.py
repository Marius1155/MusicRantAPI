"""What the detector may and may not propose.

The rule "MusicBrainz tagged no variant attribute + similar length" was not enough: it
proposed merging *different remixes* that happen to share a runtime (Erotica's "Underground
club mix" and "Masters at Work dub" are both 297000ms), because MusicBrainz frequently does
not tag a remix as a variant. Roughly 70% of a hand-checked sample were false positives.
Requiring the normalised titles to match removed all of them and kept the real duplicates.
"""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "detect_song_merges", Path(__file__).resolve().parents[1] / "scripts" / "detect_song_merges.py"
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

normalize = _mod._normalize_title
split = _mod._split_candidates
canonical = _mod._canonical


def _song(i, title, length, projects=0):
    return {"id": i, "title": title, "length": length, "projects": projects}


# --- title normalisation ---------------------------------------------------

def test_case_differences_are_the_same_title():
    assert normalize("Hanky Panky (Bare Bones Single Mix)") == normalize("Hanky Panky (Bare Bones single mix)")


def test_curly_and_straight_quotes_are_the_same_title():
    assert normalize("Hollywood (Oakenfold 12” dub)") == normalize('Hollywood (Oakenfold 12" dub)')


def test_whitespace_is_collapsed():
    assert normalize("  Vogue   ") == normalize("Vogue")


def test_different_remixes_are_different_titles():
    assert normalize("Erotica (Underground club mix)") != normalize("Erotica (Masters at Work dub)")


# --- clustering ------------------------------------------------------------

def test_two_different_remixes_of_equal_length_are_not_clustered():
    """The exact false positive that hand-checking caught."""
    members = [_song(1, "Erotica (Underground club mix)", 297000),
               _song(2, "Erotica (Masters at Work dub)", 297000)]
    assert split(members) == []


def test_same_title_within_tolerance_is_clustered():
    members = [_song(1, "Vogue", 329000), _song(2, "Vogue", 327000)]
    assert len(split(members)) == 1


def test_same_title_far_apart_in_length_is_not_clustered():
    """A radio edit and a 12-inch mix can share a title but are not the same recording."""
    members = [_song(1, "Hanky Panky", 232000), _song(2, "Hanky Panky", 396000)]
    assert split(members) == []


def test_unknown_length_is_never_clustered():
    members = [_song(1, "Vogue", 0), _song(2, "Vogue", 0)]
    assert split(members) == []


# --- canonical choice ------------------------------------------------------

def test_most_placed_song_wins():
    members = [_song(1, "Vogue", 329000, projects=1), _song(2, "Vogue", 329000, projects=9)]
    assert canonical(members)["id"] == 2


def test_ties_break_on_lowest_id_so_reruns_agree():
    """Deterministic, or the pending-pair check stops recognising its own proposals."""
    members = [_song(7, "Vogue", 329000, projects=2), _song(3, "Vogue", 329000, projects=2)]
    assert canonical(members)["id"] == 3
