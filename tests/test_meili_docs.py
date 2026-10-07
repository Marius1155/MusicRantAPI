"""Meilisearch document building and visibility predicates (pure, no network).

The predicates are the load-bearing part: they decide what leaves Postgres and enters a
second datastore. A wrong `is_indexable_*` doesn't fail loudly - it silently publishes a
deleted post or a deleted account into a search index, so these are pinned by test.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.search import meili


def _user(**kw):
    base = dict(id=1, username="kimfan", display_name="Kim Fan", followers_count=12,
                is_active=True, is_verified=True, deleted_at=None)
    return SimpleNamespace(**{**base, **kw})


def _review(**kw):
    base = dict(id=5, search_text="some post text", popularity_score=1.5, is_deleted=False, is_latest=True)
    return SimpleNamespace(**{**base, **kw})


# --- document ids ----------------------------------------------------------

def test_every_content_type_produces_a_legal_document_id():
    # Meilisearch accepts [a-zA-Z0-9_-] only. The natural "songs:123" form is illegal,
    # and music_videos/performance_videos are the types that would break a naive scheme.
    for ct in ("songs", "projects", "artists", "music_videos", "performance_videos",
               "events", "event_series"):
        doc_id = meili.catalog_doc_id(ct, 678)
        assert meili._DOC_ID_RE.match(doc_id), doc_id
        assert ":" not in doc_id


def test_document_ids_are_unique_across_types_for_the_same_row_id():
    assert meili.catalog_doc_id("songs", 1) != meili.catalog_doc_id("projects", 1)


# --- dedup key -------------------------------------------------------------

def test_the_same_song_by_the_same_artist_collapses_to_one_key():
    """Same title + same artist across live albums, bootlegs and greatest-hits.

    Measured on prod: of 40 rows titled "Vogue", only 3 are Madonna's - the rest are 37
    genuinely different artists (Ladybird, Chipmunks on Speed, Sissy Spacek...) who each
    recorded a song by that name. So dedup collapses 40 -> 37, not 40 -> 1. It removes
    true duplicates and nothing else; ranking, not dedup, is what puts Madonna first.
    """
    variants = ["Vogue", "vogue", "VOGUE", "Vogue!", "  Vogue  "]
    keys = {meili.normalise_dedup_key("songs", v, "Madonna") for v in variants}
    assert len(keys) == 1


def test_accents_fold_the_way_postgres_unaccent_does():
    assert (meili.normalise_dedup_key("songs", "Café", "Beyoncé")
            == meili.normalise_dedup_key("songs", "Cafe", "Beyonce"))


def test_a_song_and_an_album_of_the_same_name_never_collapse():
    # content_type is in the key precisely so "Vogue" the single and "Vogue" the album
    # stay separate results rather than one hiding the other.
    assert (meili.normalise_dedup_key("songs", "Vogue", "Madonna")
            != meili.normalise_dedup_key("projects", "Vogue", "Madonna"))


def test_the_same_title_by_different_artists_stays_separate():
    # Covers are not duplicates. A work-alone key would merge Madonna with a lullaby cover.
    assert (meili.normalise_dedup_key("songs", "Vogue", "Madonna")
            != meili.normalise_dedup_key("songs", "Vogue", "Rockabye Baby!"))


def test_a_missing_artist_does_not_crash_or_merge_everything():
    key = meili.normalise_dedup_key("events", "Glastonbury 2026", None)
    assert key.startswith("events|glastonbury 2026|")


# --- catalog documents -----------------------------------------------------

def test_catalog_doc_carries_what_ranking_and_hydration_need():
    doc = meili.build_catalog_doc("songs", 12345, "Detour", ["Kim Petras"], popularity_score=12.5)
    assert doc["id"] == "songs-12345"
    assert doc["entity_id"] == 12345          # hydration reads this, not the composite id
    assert doc["content_type"] == "songs"     # the picker filter
    assert doc["popularity_score"] == 12.5    # the ranking tiebreaker
    assert doc["dedup_key"] == "songs|detour|kim petras"


def test_multiple_artists_are_all_searchable_but_only_the_first_keys_the_dedup():
    doc = meili.build_catalog_doc("songs", 1, "Telephone", ["Lady Gaga", "Beyoncé"])
    assert "Lady Gaga" in doc["artists"] and "Beyoncé" in doc["artists"]
    assert doc["dedup_key"].endswith("|lady gaga")


def test_a_type_with_no_artists_still_builds():
    doc = meili.build_catalog_doc("events", 3, "Glastonbury")
    assert doc["artists"] == ""


def test_none_popularity_becomes_zero_not_none():
    # Meilisearch sorts on this; a null would break the ranking rule rather than rank last.
    doc = meili.build_catalog_doc("songs", 1, "X", [], popularity_score=None)
    assert doc["popularity_score"] == 0.0


# --- visibility: users -----------------------------------------------------

def test_an_ordinary_user_is_indexable():
    assert meili.is_indexable_user(_user())


def test_a_deactivated_user_is_not_indexed():
    assert not meili.is_indexable_user(_user(is_active=False))


def test_a_soft_deleted_user_is_not_indexed():
    # DELETE /users/me sets deleted_at and the account becomes inaccessible immediately,
    # so it must not linger in search for the 30-day purge window.
    assert not meili.is_indexable_user(_user(deleted_at="2026-09-01T00:00:00Z"))


def test_an_unverified_user_is_not_indexed():
    """A signup flood creates rows that are active and undeleted, so without this an
    attacker could fill search with junk profiles. Unverified accounts are also pruned
    after 48h, so indexing one publishes a profile that is usually deleted within days."""
    assert not meili.is_indexable_user(_user(is_verified=False))


def test_a_suspended_user_is_still_indexed():
    # Matches fts.search_users, which does not filter is_suspended. Pinned so that if the
    # product decision changes it is a deliberate edit here, not an accident.
    assert meili.is_indexable_user(_user(is_suspended=True))


def test_user_doc_does_not_carry_bio_or_email():
    doc = meili.build_user_doc(_user())
    assert set(doc) == {"id", "username", "display_name", "followers_count"}


def test_a_user_with_no_display_name_builds():
    assert meili.build_user_doc(_user(display_name=None))["display_name"] == ""


# --- visibility: posts -----------------------------------------------------

def test_an_ordinary_post_is_indexable():
    assert meili.is_indexable_post(_review())


def test_a_deleted_post_is_not_indexed():
    assert not meili.is_indexable_post(_review(is_deleted=True))


def test_a_superseded_review_is_not_indexed():
    assert not meili.is_indexable_post(_review(is_latest=False))


def test_a_tombstone_is_not_indexed():
    # Deleted but kept because it has replies: text is scrubbed, so search_text is empty.
    assert not meili.is_indexable_post(_review(is_deleted=True, search_text=""))


def test_a_repost_is_not_indexed():
    # Reposts are created with search_text="" - they carry no text of their own.
    assert not meili.is_indexable_post(_review(search_text="", repost_of_id=99))


def test_post_doc_carries_only_the_prebuilt_search_text():
    doc = meili.build_post_doc(_review())
    assert set(doc) == {"id", "text", "popularity_score"}


# --- configuration ---------------------------------------------------------

def test_disabled_when_no_url_is_configured(monkeypatch):
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    assert not meili.enabled()


def test_enabled_once_a_url_is_configured(monkeypatch):
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://10.0.0.5:7700")
    assert meili.enabled()


def test_popularity_is_the_last_ranking_rule_not_the_first():
    """Relevance first, popularity only as a tiebreaker - the explicit requirement.
    If popularity moved earlier, a popular near-match would beat an exact one."""
    for index in (meili.CATALOG_INDEX, meili.POSTS_INDEX):
        rules = meili.INDEX_SETTINGS[index]["rankingRules"]
        assert rules[-1] == "popularity_score:desc"
        assert rules.index("exactness") < len(rules) - 1
    assert meili.INDEX_SETTINGS[meili.USERS_INDEX]["rankingRules"][-1] == "followers_count:desc"


def test_users_index_searches_only_username_and_display_name():
    # Parity with what Postgres FTS exposes today (auth._user_search_text).
    assert meili.INDEX_SETTINGS[meili.USERS_INDEX]["searchableAttributes"] == [
        "username", "display_name"
    ]


def test_title_outranks_artists_in_the_catalog_attribute_order():
    assert meili.INDEX_SETTINGS[meili.CATALOG_INDEX]["searchableAttributes"] == [
        "title", "artists"
    ]


def test_every_index_has_settings_defined():
    for index in (meili.CATALOG_INDEX, meili.USERS_INDEX, meili.POSTS_INDEX):
        assert index in meili.INDEX_SETTINGS


def test_the_distinct_attribute_is_declared_filterable():
    """Meilisearch refuses a `distinct` attribute that isn't filterable, and it fails at
    query time with an error rather than at configuration time - so the index looked fine
    and every deduped search 400'd. Caught on the spike box; pinned here."""
    catalog = meili.INDEX_SETTINGS[meili.CATALOG_INDEX]
    assert "dedup_key" in catalog["filterableAttributes"]
    assert "content_type" in catalog["filterableAttributes"]


# --- failure behaviour -----------------------------------------------------
# The design decision is fail-fast: on a Meilisearch error the endpoint 503s rather than
# falling back to Postgres FTS, because that fallback IS the >30s query this replaces -
# under load it would convert a search outage into a database outage. That only holds if
# errors actually propagate, so these pin it.

def test_searching_while_disabled_raises_rather_than_returning_nothing(monkeypatch):
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    with pytest.raises(meili.MeiliError):
        asyncio.run(meili.search(meili.CATALOG_INDEX, "vogue", limit=5))


def test_an_unreachable_server_raises_rather_than_returning_empty_hits(monkeypatch):
    """Empty hits would render as "no results", quietly hiding an outage behind a
    plausible-looking empty page. It must surface as an error instead."""
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(settings, "MEILISEARCH_TIMEOUT", 0.05)
    with pytest.raises(meili.MeiliError):
        asyncio.run(meili.search(meili.CATALOG_INDEX, "vogue", limit=5))


def test_health_reports_false_instead_of_raising(monkeypatch):
    # health() is the one call that answers a question rather than serving a user, so it
    # returns a verdict; the backfill's --check uses it to fail early with a clear message.
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(settings, "MEILISEARCH_TIMEOUT", 0.05)
    assert asyncio.run(meili.health()) is False


# --- work-based dedup -------------------------------------------------------

def test_same_work_collapses_across_recordings():
    """Madonna's twelve "Vogue" recordings (studio, tours, edits) are one song; search
    should offer one of them."""
    from app.search import meili

    studio = meili.build_catalog_doc("songs", 442664, "Vogue", ["Madonna"],
                                     work_mbid="1d2f45f0-0000-4000-8000-000000000001")
    live = meili.build_catalog_doc("songs", 30347972, "Vogue (live)", ["Madonna"],
                                   work_mbid="1d2f45f0-0000-4000-8000-000000000001")
    assert studio["dedup_key"] == live["dedup_key"]


def test_different_works_with_one_title_stay_apart():
    """The regression this exists for: Madonna has two distinct songs called "Forbidden
    Love" (Bedtime Stories 1994, Confessions on a Dance Floor 2005). Title + artist made
    them one key, so searching "Forbidden Love Madonna" only ever returned the 1994 one."""
    from app.search import meili

    ballad = meili.build_catalog_doc("songs", 510881, "Forbidden Love", ["Madonna"],
                                     work_mbid="aaaaaaaa-0000-4000-8000-000000000001")
    dance = meili.build_catalog_doc("songs", 4571356, "Forbidden Love", ["Madonna"],
                                    work_mbid="bbbbbbbb-0000-4000-8000-000000000002")
    assert ballad["dedup_key"] != dance["dedup_key"]


def test_no_work_falls_back_to_title_and_artist():
    """Unknown work (no link, or a medley linking several) keeps the old behaviour rather
    than splitting one song into many."""
    from app.search import meili

    a = meili.build_catalog_doc("songs", 1, "Vogue", ["Madonna"])
    b = meili.build_catalog_doc("songs", 2, "Vogue", ["Madonna"])
    assert a["dedup_key"] == b["dedup_key"] == "songs|vogue|madonna"


def test_a_work_never_collides_with_a_title():
    """The work is prefixed, so a title that happens to look like an MBID cannot collide
    with a real work key."""
    from app.search import meili

    work = meili.normalise_dedup_key("songs", "x", "a", "aaaaaaaa-0000-4000-8000-00000000000f")
    titled = meili.normalise_dedup_key("songs", "aaaaaaaa-0000-4000-8000-00000000000f", "a")
    assert work != titled


def test_the_work_is_case_insensitive():
    """MBIDs arrive from two paths (derivation and the backfill); casing must not split a
    group in half."""
    from app.search import meili

    upper = meili.build_catalog_doc("songs", 1, "Vogue", ["Madonna"],
                                    work_mbid="AAAAAAAA-0000-4000-8000-000000000001")
    lower = meili.build_catalog_doc("songs", 2, "Vogue", ["Madonna"],
                                    work_mbid="aaaaaaaa-0000-4000-8000-000000000001")
    assert upper["dedup_key"] == lower["dedup_key"]


def test_other_types_are_unaffected():
    """Only songs carry a work; albums and videos still dedupe on the title."""
    from app.search import meili

    doc = meili.build_catalog_doc("projects", 7, "Erotica", ["Madonna"])
    assert doc["dedup_key"] == "projects|erotica|madonna"
