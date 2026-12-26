"""derive._rg_fingerprint: stable for the same mirror rows, different when any of them change."""
import copy

from app.imports.musicbrainz.derive import _rg_fingerprint

GENRES = {"pop", "rock"}


def _inputs():
    artist = {"artist_credit": 7, "position": 0, "artist_id": 1, "gid": "a-1", "name": "Kim",
              "begin_year": 1992, "begin_month": None, "begin_day": None,
              "artist_type": "Person", "gender": "Female", "area_name": "Germany"}
    return dict(
        rg={"gid": "rg-1", "name": "Detour", "primary_type": 1, "artist_credit": 7},
        rel={"id": 10, "gid": "rel-1", "barcode": "123"},
        secondary=["Live"], first_iso="2026-05-29", earliest=(2026, 5, 29), expected=13,
        label=("Label", "lab-1"),
        tracks=[{"recording": 100, "position": 1, "disc": 1, "name": "Song", "length": 1000},
                {"recording": 101, "position": 2, "disc": 1, "name": "Other", "length": 2000}],
        recording_detail={100: {"gid": "r-100", "name": "Song", "length": 1000, "artist_credit": 7},
                          101: {"gid": "r-101", "name": "Other", "length": 2000, "artist_credit": 7}},
        rec_isrc={100: ("AA", ["AA", "BB"]), 101: (None, [])},
        rec_release_date={100: "2026-05-29", 101: "2026-05-29"},
        rec_works={100: "w-1"},
        credit_artists={7: [1]},
        artist_detail={1: artist},
        rg_tag_rows=[{"tag_name": "pop", "count": 3}, {"tag_name": "junk", "count": 9}],
        rel_link_rows=[{"url": "https://x/1", "link_type": "a"}],
        rg_link_rows=[{"url": "https://x/2", "link_type": "b"}],
        rec_tags={100: [{"tag_name": "rock", "count": 1}]},
        rec_links={},
        art_tags={},
        art_links={1: [{"url": "https://site", "link_type": "official"}]},
        genre_names=GENRES,
    )


def fp(args):
    return _rg_fingerprint(**args)


def test_same_rows_same_fingerprint():
    assert fp(_inputs()) == fp(_inputs())
    assert len(fp(_inputs())) == 32


def test_row_order_does_not_matter():
    a = _inputs()
    a["tracks"].reverse()
    a["rel_link_rows"], a["rg_link_rows"] = [], a["rel_link_rows"] + a["rg_link_rows"]
    assert fp(a) == fp(_inputs())


def test_which_credit_an_artist_was_seen_under_does_not_matter():
    a = _inputs()
    a["artist_detail"][1]["artist_credit"] = 99
    a["artist_detail"][1]["position"] = 3
    assert fp(a) == fp(_inputs())


def test_non_genre_tags_are_ignored():
    a = _inputs()
    a["rg_tag_rows"].append({"tag_name": "seen live", "count": 4})
    assert fp(a) == fp(_inputs())


def _changed(mutate):
    a = copy.deepcopy(_inputs())
    mutate(a)
    return fp(a) != fp(_inputs())


def test_any_written_value_changes_it():
    assert _changed(lambda a: a["tracks"][0].update(name="Song (fixed)"))
    assert _changed(lambda a: a["tracks"].pop())
    assert _changed(lambda a: a["recording_detail"][100].update(length=1001))
    assert _changed(lambda a: a["rec_isrc"].update({101: ("CC", ["CC"])}))
    assert _changed(lambda a: a["rec_release_date"].update({100: "2026-05-30"}))
    assert _changed(lambda a: a["rec_works"].pop(100))
    assert _changed(lambda a: a["rg"].update(name="Detour (Deluxe)"))
    assert _changed(lambda a: a.update(secondary=[]))
    assert _changed(lambda a: a.update(expected=12))
    assert _changed(lambda a: a.update(label=None))
    assert _changed(lambda a: a["rg_tag_rows"].append({"tag_name": "rock", "count": 1}))
    assert _changed(lambda a: a["rec_links"].update({101: [{"url": "https://y", "link_type": "c"}]}))
    assert _changed(lambda a: a["artist_detail"][1].update(name="Kim P."))
    assert _changed(lambda a: a["art_links"].pop(1))
