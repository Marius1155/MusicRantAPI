"""The song page's "Alternative Versions" list.

Pure-query tests: they assert the WHERE clause the service builds, because the real query
needs a Postgres session and the model's generated tsvector can't build on SQLite.
"""
from types import SimpleNamespace

from app.services.catalog.songs import _versions_query


def _song(sid, work):
    return SimpleNamespace(id=sid, work_mbid=work)


def test_a_song_without_a_work_has_no_versions():
    """Four in five songs have no MusicBrainz work. That must be an empty section, not a
    query matching every other work-less song in the catalog."""
    assert _versions_query(_song(1, None)) is None
    assert _versions_query(_song(1, "")) is None


def test_versions_match_the_work_and_exclude_the_song_itself():
    stmt = _versions_query(_song(510881, "b8e9e945"))
    where = str(stmt.whereclause)
    assert "songs.work_mbid" in where
    assert "songs.id !=" in where


def test_two_works_of_one_title_do_not_see_each_other():
    """Madonna's 1994 and 2005 "Forbidden Love"s are different works, so neither should list
    the other as a version of itself - the same distinction search dedupes on."""
    ballad = _versions_query(_song(510881, "b8e9e945"))
    dance = _versions_query(_song(4571356, "e43ad6e1"))
    assert ballad.compare(dance) is False


def test_the_preview_cap_is_small_enough_to_embed():
    """It rides on the detail response, so it must stay a rail rather than a full list; the
    "Vogue" work alone has 108 recordings."""
    from app.services.catalog.songs import ALTERNATIVE_VERSIONS_PREVIEW
    assert 0 < ALTERNATIVE_VERSIONS_PREVIEW <= 20
