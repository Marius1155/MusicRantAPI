"""Sync-by-id semantics: does the index end up matching Postgres?

Every indexing call is "make the index match the database for these ids", so create, edit
and delete are the same operation and a caller cannot pick the wrong one. The cases worth
pinning are the removals - a document left behind for a row that is gone still ranks, then
hydrates from Postgres to nothing, and for a deleted account that is a privacy problem
rather than a stale cache.
"""
import asyncio
from types import SimpleNamespace

from app.core.config import settings
from app.search import indexing, meili


class _FakeDB:
    """Stands in for the session: returns preloaded rows for any select()."""

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, *_a, **_kw):
        rows, self._rows = self._rows[0], self._rows[1:]
        return SimpleNamespace(
            all=lambda: rows,
            scalars=lambda: SimpleNamespace(all=lambda: rows),
        )


class _Captured:
    """Records what would have been sent to Meilisearch."""

    def __init__(self):
        self.added, self.deleted = [], []

    def install(self, monkeypatch):
        monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

        async def add(index, docs):
            self.added.append((index, docs))

        async def delete(index, ids):
            self.deleted.append((index, ids))

        monkeypatch.setattr(meili, "add_documents", add)
        monkeypatch.setattr(meili, "delete_documents", delete)
        return self


def _user(uid, **kw):
    base = dict(id=uid, username=f"u{uid}", display_name="X", followers_count=0,
                is_active=True, is_verified=True, deleted_at=None)
    return SimpleNamespace(**{**base, **kw})


def _review(rid, **kw):
    base = dict(id=rid, search_text="text", popularity_score=0.0, is_deleted=False, is_latest=True)
    return SimpleNamespace(**{**base, **kw})


# --- catalog ---------------------------------------------------------------

def test_a_row_that_still_exists_is_upserted(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(1, "Detour", 5.0, None)], [(1, "Kim Petras")]])
    added, removed = asyncio.run(indexing.sync_catalog(db, "songs", [1]))
    assert (added, removed) == (1, 0)
    assert cap.added[0][1][0]["id"] == "songs-1"


def test_a_merged_away_song_has_its_document_removed(monkeypatch):
    """song_merge deletes the loser row. Asking to sync it must produce a deletion, not a
    no-op - otherwise the merged-away song keeps ranking and hydrates to a blank result."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(10, "Winner", 1.0, None)], [(10, "Artist")]])   # id 11 is gone
    added, removed = asyncio.run(indexing.sync_catalog(db, "songs", [10, 11]))
    assert (added, removed) == (1, 1)
    assert cap.deleted[0][1] == ["songs-11"]


def test_a_songs_work_reaches_its_document(monkeypatch):
    """sync_catalog must select and pass the work. Rebuilding a doc without it would drop
    the song back to the title+artist key and re-collide it with the artist's other song
    of the same name."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(1, "Forbidden Love", 0.0, "aaaa-bbbb")], [(1, "Madonna")]])
    asyncio.run(indexing.sync_catalog(db, "songs", [1]))
    assert cap.added[0][1][0]["dedup_key"] == "songs|work:aaaa-bbbb|madonna"


def test_types_without_a_work_are_not_asked_for_one(monkeypatch):
    """Only songs have the column; selecting it on projects would be a SQL error."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(4, "Erotica", 0.0)], [(4, "Madonna")]])
    asyncio.run(indexing.sync_catalog(db, "projects", [4]))
    assert cap.added[0][1][0]["dedup_key"] == "projects|erotica|madonna"


def test_nothing_is_sent_when_meilisearch_is_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    db = _FakeDB([])
    assert asyncio.run(indexing.sync_catalog(db, "songs", [1])) == (0, 0)


def test_duplicate_ids_are_collapsed(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(1, "A", 0.0, None)], [(1, "Artist")]])
    asyncio.run(indexing.sync_catalog(db, "songs", [1, 1, 1]))
    assert len(cap.added[0][1]) == 1


# --- users -----------------------------------------------------------------

def test_a_soft_deleted_account_is_removed_not_reindexed(monkeypatch):
    """DELETE /users/me makes the account inaccessible immediately, so the profile has to
    leave search now - not when the purge job runs 30 days later."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(1, deleted_at="2026-09-01")]])
    added, removed = asyncio.run(indexing.sync_users(db, [1]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [1]


def test_a_pruned_unverified_account_is_removed(monkeypatch):
    """prune_unverified_accounts hard-deletes the row; the id then resolves to nothing."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[]])
    added, removed = asyncio.run(indexing.sync_users(db, [42]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [42]


def test_an_unverified_account_is_not_indexed(monkeypatch):
    """Signup no longer indexes; /verify-email does. A row that never verifies must not
    appear, and if one were already indexed a re-sync must remove it."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(9, is_verified=False)]])
    added, removed = asyncio.run(indexing.sync_users(db, [9]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [9]


def test_a_live_account_is_upserted(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(3)]])
    assert asyncio.run(indexing.sync_users(db, [3])) == (1, 0)
    assert cap.added[0][1][0]["username"] == "u3"


# --- posts -----------------------------------------------------------------

def test_a_deleted_post_is_removed(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_review(7, is_deleted=True)]])
    added, removed = asyncio.run(indexing.sync_posts(db, [7]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [7]


def test_editing_a_post_reindexes_it(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_review(7, search_text="edited words")]])
    asyncio.run(indexing.sync_posts(db, [7]))
    assert cap.added[0][1][0]["text"] == "edited words"


# --- best_effort -----------------------------------------------------------

def test_best_effort_swallows_a_meilisearch_outage(monkeypatch):
    """Catalog derivation must not fail because the index is unreachable - the Postgres
    write is the real work and the index is rebuildable from it."""
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

    async def boom():
        raise meili.MeiliError("unreachable")

    asyncio.run(indexing.best_effort(boom()))   # must not raise


def test_best_effort_does_not_hide_other_errors(monkeypatch):
    """Only Meilisearch failures are tolerated; a bug in our own code should surface."""
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

    async def boom():
        raise ValueError("a real bug")

    try:
        asyncio.run(indexing.best_effort(boom()))
    except ValueError:
        return
    raise AssertionError("best_effort swallowed a non-Meilisearch error")


# --- query path -------------------------------------------------------------

def _stub_multi_search(monkeypatch, hits_by_type):
    """Answer meili.multi_search from {content_type: [scores]}, recording the queries sent."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")
    sent = []

    async def fake_multi_search(queries):
        sent.extend(queries)
        results = []
        for query, (content_type, _) in zip(queries, fts.MUSIC_TARGETS):
            scores = hits_by_type.get(content_type, [])[: query["limit"]]
            results.append({"hits": [
                {"content_type": content_type, "entity_id": i, "_rankingScore": score}
                for i, score in enumerate(scores)
            ]})
        return results

    monkeypatch.setattr(meili, "multi_search", fake_multi_search)
    return sent


def test_music_search_uses_the_index_when_configured(monkeypatch):
    """search_music must return (content_type, id) pairs whichever backend answers, because
    services.search hydrates from Postgres on that contract."""
    from app.search import fts

    _stub_multi_search(monkeypatch, {"songs": [0.9], "projects": [0.8]})
    got = asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))
    assert got == [("songs", 0), ("projects", 0)]


def test_blended_search_queries_every_type_once(monkeypatch):
    """One filtered query per music type, in a single round trip."""
    from app.search import fts

    sent = _stub_multi_search(monkeypatch, {})
    asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))

    assert len(sent) == len(fts.MUSIC_TARGETS)
    assert [q["filter"] for q in sent] == [
        f"content_type = {ct}" for ct, _ in fts.MUSIC_TARGETS
    ]
    # Without a comparable score there is nothing to order a merge round by.
    assert all(q["showRankingScore"] for q in sent)


def test_only_the_dump_derived_types_dedupe(monkeypatch):
    """Songs and albums collapse near-duplicates; artists and user-created rows must not,
    or two distinct rows sharing a name would hide each other."""
    from app.search import fts

    sent = _stub_multi_search(monkeypatch, {})
    asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))
    distinct = {ct: q.get("distinct") for (ct, _), q in zip(fts.MUSIC_TARGETS, sent)}

    assert distinct["songs"] == "dedup_key"
    assert distinct["projects"] == "dedup_key"
    for content_type in ("artists", "music_videos", "performance_videos",
                         "events", "event_series"):
        assert distinct[content_type] is None


def test_a_rare_type_survives_a_page_full_of_songs(monkeypatch):
    """The regression this quota exists for: a music video scoring below every same-titled
    song used to land around rank 100, so it never reached the first page."""
    from app.search import fts

    _stub_multi_search(monkeypatch, {
        "songs": [0.9] * 50,        # 50 identically-titled songs, all outranking the video
        "music_videos": [0.4],
    })
    page = asyncio.run(fts.search_music(None, "abracadabra", limit=20, offset=0))

    # It lands in the first round (6 songs + the video), not at rank 100.
    assert page.index(("music_videos", 0)) == 6
    # Still relevance-ordered within that round, so the better-scoring songs come first.
    assert page[0] == ("songs", 0)
    # The rest of the page is songs, because nothing else matched - a quota reserves a turn,
    # it does not hold slots empty.
    assert sum(1 for content_type, _ in page if content_type == "songs") == 19


def test_one_type_alone_still_fills_the_page(monkeypatch):
    """Quotas must not shrink a page: types with no hits contribute nothing to a round, so
    a songs-only query returns 20 songs rather than the 6 a fixed slot count would give."""
    from app.search import fts

    _stub_multi_search(monkeypatch, {"songs": [0.9] * 100})
    page = asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))

    assert len(page) == 20
    assert {content_type for content_type, _ in page} == {"songs"}


def test_paging_does_not_repeat_or_skip(monkeypatch):
    """Page 2 must continue the same merged ordering, since the merge is recomputed per
    request rather than carried in a cursor."""
    from app.search import fts

    hits = {"songs": [0.9] * 40, "projects": [0.8] * 40, "music_videos": [0.4] * 5}
    _stub_multi_search(monkeypatch, hits)

    first = asyncio.run(fts.search_music(None, "q", limit=20, offset=0))
    second = asyncio.run(fts.search_music(None, "q", limit=20, offset=20))

    assert len(first) == len(second) == 20
    assert not set(first) & set(second)


def test_deep_offsets_stay_bounded(monkeypatch):
    """A deep offset must not turn into an unbounded per-type fetch."""
    from app.search import fts

    sent = _stub_multi_search(monkeypatch, {})
    asyncio.run(fts.search_music(None, "q", limit=20, offset=100_000))
    assert all(q["limit"] == fts._MAX_POOL_PER_TYPE for q in sent)


def test_the_artist_picker_does_not_dedupe(monkeypatch):
    """dedup_key for an artist is just the name, so distinct would collapse genuinely
    different artists who share one."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")
    seen = {}

    async def fake_search(index, query, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(meili, "search", fake_search)
    asyncio.run(fts.search_artists(_FakeDB([[]]), "nirvana", limit=5, offset=0))
    assert seen["distinct"] is None
    assert seen["content_type"] == "artists"


def test_postgres_is_used_when_the_index_is_unconfigured(monkeypatch):
    """Unset MEILISEARCH_URL keeps dev and tests on the in-database path."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    called = {}

    async def fake_pg(session, query, *, limit, offset):
        called["yes"] = True
        return []

    monkeypatch.setattr(fts, "_search_music_postgres", fake_pg)
    asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))
    assert called.get("yes")
