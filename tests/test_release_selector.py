"""Which edition of an album is imported, and that a Dolby Atmos / clean edition doesn't turn
its songs into second copies. Modelled on Slayyyter's "WOR$T GIRL IN AMERICA / wor$t man in
america", whose Atmos edition ties with the normal one on tracks and date."""
from app.imports.musicbrainz.release_selector import (
    ReleaseCandidate, is_alternate_edition, select_best_release, standard_recordings,
    with_standard_recordings,
)


def _rel(i, tracks=23, comment="", date=(2026, 12, 4)):
    return ReleaseCandidate(
        int_id=i, gid=f"r{i}", release_group_int_id=1, artist_credit_id=1,
        date_year=date[0], date_month=date[1], date_day=date[2],
        valid_track_count=tracks, is_alternate=is_alternate_edition(comment),
    )


def _rec(name, length, comment="", credit=1):
    return {"name": name, "length": length, "comment": comment, "artist_credit": credit}


def _t(recording, position):
    return {"recording": recording, "position": position, "disc": 1, "name": "x", "length": 1}


def test_the_normal_edition_wins_a_tie_whatever_the_order():
    atmos, normal = _rel(1, comment="Dolby Atmos mix"), _rel(2)
    assert select_best_release([atmos, normal]).int_id == 2
    assert select_best_release([normal, atmos]).int_id == 2
    # even when the other one came out first
    assert select_best_release([_rel(1, comment="clean", date=(2026, 1, 1)), normal]).int_id == 2


def test_more_tracks_still_wins():
    assert select_best_release([_rel(1, 25, "Dolby Atmos mix"), _rel(2, 23)]).int_id == 1
    assert select_best_release([_rel(1, 9), _rel(2, 23)]).int_id == 2


def test_what_counts_as_another_mix():
    for c in ("Dolby Atmos mix", "dolby atmos", "360 Reality Audio", "clean", "5.1 surround mix"):
        assert is_alternate_edition(c), c
    for c in ("", None, "signed", "coke bottle clear", "deluxe", "acoustic", "Cleanse the Soul"):
        assert not is_alternate_edition(c), c


def test_an_atmos_recording_stands_for_the_normal_one():
    recs = {
        1: _rec("I’M ACTUALLY KINDA FAMOUS", 156000),
        2: _rec("I'm actually kinda famous", 156400, "Dolby Atmos mix"),
        3: _rec("CRANK", 175733),
        4: _rec("CRANK", 199000, "Dolby Atmos mix"),          # another length: another version
        5: _rec("CRANK", 175733, "Dolby Atmos mix", credit=2),  # another artist
        6: _rec("only in atmos", 100000, "Dolby Atmos mix"),
        7: _rec("CRANK", 175733, "live"),
        8: _rec("CRANK", None, "Dolby Atmos mix"),            # unknown length proves nothing
    }
    assert standard_recordings(recs) == {2: 1}


def test_swapping_keeps_positions_and_bonus_tracks():
    out = with_standard_recordings([_t(2, 1), _t(6, 2)], {2: 1})
    assert [(t["recording"], t["position"]) for t in out] == [(1, 1), (6, 2)]


def test_a_release_with_both_mixes_lists_each_song_once():
    out = with_standard_recordings([_t(1, 1), _t(3, 2), _t(2, 3)], {2: 1})
    assert [t["recording"] for t in out] == [1, 3]
